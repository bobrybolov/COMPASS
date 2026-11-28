"""Dataset scenario editor, verified preview, resumable job, and offline reader."""
from __future__ import annotations

from .ui_text import ui, join_text, diagnostic

from itertools import islice
import json
from pathlib import Path
import sys
import tempfile

from PySide6.QtCore import QProcess, QProcessEnvironment, QSignalBlocker, QTimer, QUrl
from PySide6.QtGui import QDesktopServices
from PySide6.QtWidgets import QGridLayout, QHBoxLayout, QHeaderView, QVBoxLayout
from .qt_text import QCheckBox, QComboBox, QFileDialog, QGroupBox, QInputDialog, QLabel, QLineEdit, QPlainTextEdit, QProgressBar, QPushButton, QSpinBox, QTableWidget, QTableWidgetItem, QWidget

from .adaptive_ui import Task
from . import analysis_check_sensitivity as C
from . import analysis_dataset as D
from . import analysis_object_risk as R
from . import analysis_scenarios as S
from .analysis_contracts import TARGETS, RouteError, atomic_json, inside, read, require, sealed
from .analysis_dataset_math import COUNTS, DEPTHS, DOMAINS, number
from .analysis_scenario_panels import DEPTH, METRIC_CAPTIONS, caption, formatted, reason
from .analysis_scenario_metrics import compare

LABELS = {
    'SCENARIO_RECIPES':ui('Рецепты и состав'),'SCENARIO_SCENES':ui('Сцены, очередь и решения'),
    'SCENARIO_METRICS':ui('Числа, плотности и флуоресценция'),'SCENARIO_CONTRASTS':ui('Сравнения с базой'),
    'SCENARIO_SUPPORTS':ui('Физические и RAW-опоры'),'SCENARIO_OBJECTS':ui('Маски и исходные ID'),
    'OBJECT_RISK_EVIDENCE':ui('Основания по каждому ID'),'RISK_COVERAGE':ui('Покрытие признаков'),
    'RISK_EXCLUSIONS':ui('Пересечения причин исключения'),'CHECK_DONORS':'CHECK · GT и FP/FN',
    'CHECK_INFLUENCE':ui('CHECK · коэффициент и влияние стека'),
    'CHECK_PAIRED_INFLUENCE':ui('CHECK · влияние одного файла на пару'),
    'CHECK_APPLICABILITY':ui('CHECK · пригодность каждой сцены'),'COUNT_SENSITIVITY':ui('Чувствительность счёта'),
    'SENSITIVITY_MAPS':ui('Карты чувствительности'),'SCENARIO_DEPTH':ui('Native RAW по исходным Z'),'SCENARIO_Z':ui('Представленность в Z'),
    'SCENARIO_P18':ui('Рейтинги P18'),'SCENARIO_CLUSTERS':ui('Состав кластеров'),'SCENARIO_MORPHOMETRY':ui('Морфометрия'),
    'SCENARIO_DISTRIBUTION_STATE':ui('Пространственные кривые и гистограммы'),
}
RISK_LABELS=dict(zip(R.FEATURES,(ui('Фрагментация'),ui('Меньше 3 Z-слоёв'),ui('Неоднозначная сшивка'),
    ui('Размер вне TRAIN'),ui('Низкий контраст'),ui('Низкий запас логита'),ui('Предупреждение flow'))))
MODE_LABELS=dict(zip(C.MODES,(ui('Выключена'),ui('Совместимый CHECK'),ui('Гипотеза коэффициентов k'),
    ui('Диапазоны лишних u и пропущенных m'))))
PHASES=dict(INPUTS=ui('Проверка исходного снимка'),SCENARIOS=ui('Расчёт сценариев'),
    NUMERIC_COMMIT=ui('Закрепление чисел'),PUBLICATION=ui('Графики, HTML и PDF'))
STATES=dict(READY=ui('Готово к расчёту'),RUNNING=ui('Выполняется'),COMPLETE=ui('Публикация готова'),
    NUMERIC_READY=ui('Числа сохранены'),PAUSED=ui('Пауза'),INTERRUPTED=ui('Прервано'),
    CANCELLED=ui('Отменено'),ERROR=ui('Ошибка'))


def _preview(parent, queue, config):
    folder,snapshot=D.read_snapshot(parent)
    scenes={r['scene_id']:r for r in D.rows(folder,snapshot,'SCENES')}
    path=Path(queue) if queue else folder/'review-queue.json'
    canonical=S._queue(snapshot,scenes,read(path) if path.is_file() else None)
    recipe=dict(S.BASE,**config)
    rows,_,why,summary=S.membership(recipe,scenes,canonical,S._p16_states(scenes))
    chosen={r['scene_id']:r for r in rows};volumes={k:0. for k in TARGETS};loss=dict(volumes);seen=set()
    for r in D.rows(folder,snapshot,'SUPPORTS'):
        if r['filter']!='ALL_IDS' or r['domain']!=recipe['domain'] or r['depth']!=recipe['depth']:continue
        row=chosen[r['scene_id']]
        if not row['base'] or recipe['family'] and r['family']!=recipe['family'] or recipe['variant'] and r['variant']!=recipe['variant']:continue
        if number(r['V']):
            volumes[r['target']]+=r['V'];seen.add(r['target'])
            if row['included'] is False:loss[r['target']]+=r['V']
    provenance=list(D.rows(folder,snapshot,'MODEL_PROVENANCE'))
    return dict(summary=summary,reason=why,volumes={k:volumes[k] for k in seen},removed={k:loss[k] for k in seen},
        rows=sorted(rows,key=lambda r:(not r['blocked'],not r['queue_member'],r['scene_id'])),
        parent_id=snapshot['snapshot_id'],queue_id=canonical['id'] if canonical else None,
        options=dict(variant=sorted({r['variant'] for r in provenance if r['variant']}),
                     family=sorted({r['native']['acquisition_family'] for r in provenance
                         if (r.get('native') or {}).get('acquisition_family')})),
        environment=snapshot['environment'],accepted=snapshot.get('owner_acceptance'),
        availability={k:snapshot['summary'].get(k,0) for k in ('units','numeric_RAW_units','tissue_units')})


def _query(root,name,ids,target,needle,page):
    folder,result=S.read_scenarios(root,verify=False)
    manifest=result['tables'][name]
    def matches(row):
        if ids and row.get('scenario_id') and row['scenario_id'] not in ids:return False
        if target and row.get('target') and target not in row['target'].split('/'):return False
        return not needle or needle in join_text(' ', (str(row.get(k,'')) for k in ('scene_id','object_key',
            'support_key','source_unit_key','unit_key','id','reason','family','feature_id','metric_id'))).casefold()
    from .analysis_contracts import iter_rows
    if ids and name in (*S.PART_TABLES,'CHECK_DONORS'):
        parts=[s for s in manifest['shards'] if s['file'].split('-',1)[0] in ids or
               name=='CHECK_DONORS' and s['file'].startswith('check_donors-')]
        manifest=dict(rows=sum(s['rows'] for s in parts),shards=parts)
    limit=30
    rows=list(islice((r for r in iter_rows(folder/'tables',manifest) if matches(r)),page*limit,(page+1)*limit+1))
    return rows[:limit],len(rows)>limit


def _comparison(root,a,b):
    folder,value=S.read_scenarios(root,verify=False)
    sid={a,b};items={}
    for r in S.rows(folder,value,'SCENARIO_METRICS'):
        if r['scenario_id'] not in sid:continue
        key=(r['target'],r['family'],r['metric_id'])
        items.setdefault(key,{})[r['scenario_id']]=r
    for (target,family,mid),pair in items.items():
        if not sid<=pair.keys():continue
        x,y=pair[a],pair[b]
        yield dict(compare(x,y),target=target,family=family,metric_id=mid,unit=x['unit'],
            state='OBSERVED' if number(x['value']) and number(y['value']) else 'UNSUPPORTED',
            numerator_a=x['numerator'],numerator_b=y['numerator'],
            scenes_removed=sorted(set(x['included_scenes'])-set(y['included_scenes'])),
            scenes_added=sorted(set(y['included_scenes'])-set(x['included_scenes'])),
            scenario_a=a,scenario_b=b)


class ScenarioPage(QWidget):
    def __init__(self,dialog):
        super().__init__(dialog);self.dialog=dialog
        self.parent_snapshot=None;self.queue=None;self.donors=[];self.risk_reference=None;self.destination=None
        self.root=None;self.temporary=None;self.worker=None;self.pending=None;self.revision=0
        self.publication=None;self.publication_override=None;self.publication_job=None;self.publication_tmp=None
        self.result=None;self.result_path=None;self.page_number=0;self.current_rows=[]
        self.preview_data=None;self.preview_path=None;self.mode_drafts={};self.active_mode=C.OFF
        self.setObjectName('analysis-scenarios')
        layout=QVBoxLayout(self);layout.setContentsMargins(9,9,9,9)
        files=QHBoxLayout();layout.addLayout(files)
        self.choose_parent=self._button(files,ui('Использовать сводку…'),'scenario-parent',self.pick_parent)
        self.choose_queue=self._button(files,ui('Привязать очередь…'),'scenario-queue',self.pick_queue)
        self.open_saved=self._button(files,ui('Открыть сценарии…'),'scenario-open',self.open)
        self.recent=self._button(files,ui('Последняя публикация'),'scenario-latest',self.open_latest)
        self.recent.setEnabled(bool(self.dialog.page.workspace))
        self.storage=self._button(files,ui('Хранилище…'),'scenario-storage',self.pick_output)
        self.republish=self._button(files,ui('Собрать новый HTML/PDF'),'scenario-republish',self.start_publication)
        self.republish.setToolTip(ui('Использовать закреплённые числа и сохранить отчёт отдельной публикацией.'))
        files.addStretch(1)
        self.binding=QLabel(ui('Откройте закреплённую сводку Analysis.'));self.binding.setWordWrap(True);layout.addWidget(self.binding)

        axes=QGridLayout();layout.addLayout(axes);self.axes={}
        for i,(key,label,choices) in enumerate((
            ('cohort',ui('Родительский состав'),[('QC_SELECTED',ui('Подтверждённый QC')),('ALL_EXPECTED',ui('Все ожидаемые сцены'))]),
            ('scene_rule',ui('Сцены'),list(S.LABELS.items())),
            ('domain',ui('Опора'),[(d,d if not d.startswith('T_COMMON') else d+ui(' · ткань')) for d in DOMAINS]),
            ('count_rule',ui('Правило счёта'),list(zip(COUNTS,(ui('Пересечения'),ui('Якоря'),ui('Полные P10'))))),
            ('depth',ui('Глубина'),list(DEPTH.items())),
            ('family',ui('Семейство съёмки'),[(None,ui('Все (с раздельным RAW)'))]),
            ('variant',ui('Модель / сборка'),[(None,ui('Вариант снимка'))]),
        )):
            box=QComboBox();box.setObjectName('scenario-'+key)
            for code,name in choices:box.addItem(name,code)
            if key=='count_rule':box.setCurrentIndex(1)
            axes.addWidget(QLabel(label),i//3,2*(i%3));axes.addWidget(box,i//3,2*(i%3)+1)
            self.axes[key]=box;box.currentIndexChanged.connect(self.edited)
        filt=QHBoxLayout();layout.addLayout(filt)
        self.bad=QCheckBox(ui('Без P16 BAD'));self.bad.setObjectName('scenario-p16')
        self.censor=QCheckBox(ui('Без подтверждённого усечения'));self.censor.setObjectName('scenario-censor')
        filt.addWidget(self.bad);filt.addWidget(self.censor)
        self.risk=QComboBox();self.risk.setObjectName('scenario-risk')
        self.risk.addItem(ui('Риск выключен'),[])
        for key,name in RISK_LABELS.items():self.risk.addItem(name,[key])
        self.risk.addItem(ui('Геометрия и неоднозначные связи'),list(R.FEATURES[:3]))
        self.risk.addItem(ui('Все доступные признаки'),list(R.FEATURES))
        filt.addWidget(self.risk)
        self._button(filt,ui('TRAIN-референс…'),'scenario-risk-reference',self.pick_reference)
        for w,signal in ((self.bad,self.bad.toggled),(self.censor,self.censor.toggled),(self.risk,self.risk.currentIndexChanged)):
            signal.connect(self.edited)
        self.preview_button=self._button(filt,ui('Предпросмотр состава'),'scenario-preview',self.preview)
        self.preview_label=QLabel();self.preview_label.setWordWrap(True);layout.addWidget(self.preview_label)
        self.preview_label.setStyleSheet('color:#28586d')

        mode=QHBoxLayout();layout.addLayout(mode)
        mode.addWidget(QLabel(ui('Поправка счёта')))
        self.mode=QComboBox();self.mode.setObjectName('scenario-mode')
        for k,n in MODE_LABELS.items():self.mode.addItem(n,k)
        mode.addWidget(self.mode)
        self.donor=self._button(mode,ui('Подключить CHECK…'),'scenario-donor',self.pick_donors)
        self.archive=QCheckBox(ui('Ссылка на архивный CHECK'));self.archive.setObjectName('scenario-archive-context')
        mode.addWidget(self.archive);mode.addStretch(1)
        self.hypothesis=QGroupBox(ui('Несохранённая гипотеза'))
        hl=QGridLayout(self.hypothesis);layout.addWidget(self.hypothesis)
        self.explanation=QLineEdit();self.explanation.setObjectName('scenario-coefficient-source')
        self.explanation.setPlaceholderText(ui('Источник и обоснование допущения'))
        hl.addWidget(self.explanation,0,0,1,4)
        self.inputs={}
        for i,target in enumerate(TARGETS,1):
            hl.addWidget(QLabel(caption(target)),i,0)
            widgets=[]
            for j in range(3):
                v=QLineEdit();v.setObjectName(f'scenario-coefficient-{i}-{j}');hl.addWidget(v,i,j+1)
                v.textChanged.connect(self.edited);widgets.append(v)
            self.inputs[target]=widgets
        self.mode.currentIndexChanged.connect(self.mode_changed);self.explanation.textChanged.connect(self.edited)
        self.archive.toggled.connect(self.edited)

        actions=QHBoxLayout();layout.addLayout(actions)
        self.save=self._button(actions,ui('Сохранить сценарий'),'scenario-save',self.start)
        self.standard=self._button(actions,ui('Пакет основных сравнений'),'scenario-standard',lambda:self.start(standard=True))
        self.pause=self._button(actions,ui('Пауза'),'scenario-pause',lambda:self.intent('PAUSE'))
        self.resume=self._button(actions,ui('Продолжить'),'scenario-resume',lambda:self.start(resume=True))
        self.cancel=self._button(actions,ui('Отменить'),'scenario-cancel',lambda:self.intent('CANCEL'))
        self.extend=self._button(actions,ui('Продлить и продолжить'),'scenario-extend',lambda:self.start(resume=True,extend=True))
        self.minutes=QSpinBox();self.minutes.setRange(1,10080);self.minutes.setValue(120);self.minutes.setSuffix(ui(' мин'))
        actions.addWidget(self.minutes)
        self.progress=QProgressBar();self.progress.setMaximumHeight(14);layout.addWidget(self.progress)
        self.status=QLabel();self.status.setObjectName('scenario-status');self.status.setWordWrap(True);layout.addWidget(self.status)
        self.status.setStyleSheet('color:#195b56;font-weight:600')
        self.error=QLabel();self.error.setStyleSheet('color:#a43b2d');self.error.setWordWrap(True);layout.addWidget(self.error)

        result=QHBoxLayout();layout.addLayout(result)
        self.html=self._button(result,'HTML','scenario-html',lambda:self.report('HTML'))
        self.pdf=self._button(result,'PDF','scenario-pdf',lambda:self.report('PDF'))
        self.inspector=self._button(result,'XY/XZ/YZ','scenario-inspect',self.inspect)
        self.inspector.setEnabled(False)
        self.tables=QComboBox();self.tables.setObjectName('scenario-table')
        for k,n in LABELS.items():self.tables.addItem(n,k)
        self.tables.setCurrentIndex(self.tables.findData('SCENARIO_METRICS'))
        result.addWidget(self.tables,2)
        self.target=QComboBox();self.target.addItem(ui('Все каналы'),'')
        for t in TARGETS:self.target.addItem(caption(t),t)
        result.addWidget(self.target)
        self.search=QLineEdit();self.search.setPlaceholderText(ui('Сцена, ID, признак'))
        result.addWidget(self.search,1)
        self.previous=self._button(result,'‹','scenario-previous',lambda:self.move(-1))
        self.next=self._button(result,'›','scenario-next',lambda:self.move(1))
        compare_bar=QHBoxLayout();layout.addLayout(compare_bar)
        self.a=QComboBox();self.a.setObjectName('scenario-a');self.b=QComboBox();self.b.setObjectName('scenario-b')
        for label,box in ((ui('Сценарий 1'),self.a),(ui('Сценарий 2'),self.b)):
            compare_bar.addWidget(QLabel(label));compare_bar.addWidget(box,1)
        self._button(compare_bar,ui('Сравнить'),'scenario-compare',self.compare)
        self.table=QTableWidget(0,6);self.table.setObjectName('scenario-rows')
        self.table.setHorizontalHeaderLabels([ui('Канал / сцена'),ui('Показатель / ID'),ui('Значение'),ui('Знаменатель / семейство'),ui('Состояние'),ui('Причина')])
        self.table.setEditTriggers(QTableWidget.NoEditTriggers);self.table.setSelectionBehavior(QTableWidget.SelectRows)
        self.table.horizontalHeader().setSectionResizeMode(QHeaderView.Stretch)
        layout.addWidget(self.table,1)
        self.detail=QPlainTextEdit();self.detail.setReadOnly(True);self.detail.setMaximumHeight(92);layout.addWidget(self.detail)
        self.table.currentCellChanged.connect(self.selected);self.table.cellDoubleClicked.connect(lambda *_:self.guard(self.inspect))
        for box in (self.tables,self.target,self.a):
            box.currentIndexChanged.connect(self.reset_query)
        self.debounce=QTimer(self);self.debounce.setSingleShot(True);self.debounce.timeout.connect(self.reset_query)
        self.search.textChanged.connect(lambda:self.debounce.start(180))
        self.process=QProcess(self);self.process.setProcessChannelMode(QProcess.MergedChannels)
        self.process.readyReadStandardOutput.connect(self.log);self.process.finished.connect(self.finished)
        self.process.errorOccurred.connect(lambda *_:self.error.setText(self.process.errorString()))
        self.timer=QTimer(self);self.timer.timeout.connect(self.poll);self.timer.start(650)
        self.mode_changed();self.poll()

    def _button(self,row,label,name,fn):
        b=QPushButton(label);b.setObjectName(name);row.addWidget(b)
        b.clicked.connect(lambda *_:self.guard(fn))
        return b

    def guard(self,fn):
        try:fn()
        except (OSError,ValueError,RouteError,KeyError) as e:self.error.setText(diagnostic(e))

    def working(self):
        return self.process.state()!=QProcess.NotRunning

    def reading(self):
        return any(task and task.isRunning() for task in (self.worker,getattr(self,'load_task',None)))

    def _background(self,work,done,*,replace=False):
        if self.worker and self.worker.isRunning():
            if replace:self.pending=(work,done)
            return
        self.worker=Task(work,self);self.worker.done.connect(done)
        self.worker.failed.connect(self.background_error)
        self.worker.finished.connect(self._after_worker);self.worker.start()

    def background_error(self,error):
        self.loading_root=None
        self.error.setText(diagnostic(error))

    def activate(self):
        self.poll()
        if not self.parent_snapshot and self.dialog.content and not self.result:
            self.guard(self.preview)

    def _after_worker(self):
        if self.pending:
            pair=self.pending;self.pending=None
            QTimer.singleShot(0,lambda:self._background(*pair,replace=True))

    def edited(self,*_):
        self.revision+=1
        if self.preview_data:
            self.preview_label.setText(ui('Параметры изменились. Обновите предпросмотр состава.'))
        if self.result:
            self.status.setText(ui('Открыт прежний результат. Изменённая конфигурация ожидает расчёта.'))
        self._buttons()

    def mode_changed(self,*_):
        mode=self.mode.currentData();enabled=mode in (C.USER,C.MANUAL)
        self.hypothesis.setVisible(enabled);self.archive.setVisible(mode==C.USER)
        self.donor.setVisible(mode==C.CHECK)
        if self.active_mode in (C.USER,C.MANUAL):
            self.mode_drafts[self.active_mode]=(self.explanation.text(),{
                target:[w.text() for w in widgets] for target,widgets in self.inputs.items()})
        self.active_mode=mode
        explanation,fields=self.mode_drafts.get(mode,('',{}))
        with QSignalBlocker(self.explanation):self.explanation.setText(explanation)
        for target,widgets in self.inputs.items():
            for w,value in zip(widgets,fields.get(target,('', '', ''))):
                with QSignalBlocker(w):w.setText(value)
            hints=('k',ui('Нижняя граница k'),ui('Верхняя граница k')) if mode==C.USER else (
                ui('u: минимум,максимум'),ui('m: минимум,максимум'),'')
            for w,h in zip(widgets,hints):
                w.setPlaceholderText(h);w.setVisible(bool(h))
        self.edited()

    def use_parent(self,path):
        self.parent_snapshot=Path(path);self.queue=None;self.preview_data=None
        self.preview_label.clear();self.edited()
        self.binding.setText(ui('Исходная сводка · ')+self.parent_snapshot.name)
        self.preview()

    def _start_directory(self):
        if self.parent_snapshot:return str(self.parent_snapshot.parent)
        if self.dialog.page.workspace:return str(self.dialog.page.workspace.directory)
        return str(Path.home())

    def pick_parent(self):
        path=QFileDialog.getExistingDirectory(self,ui('Корень Analysis со snapshot или каталог snapshot'),
                                              self._start_directory())
        if path:self.use_parent(path)

    def pick_queue(self):
        # Legacy snapshots may need a sidecar on a shared mount. Read that
        # explicit path in the preview worker, without scanning its directory.
        name,accepted=QInputDialog.getText(self,ui('Замороженная очередь AF488'),
            ui('Вставьте путь к файлу очереди (.json)'),text=str(self.queue or ''))
        if accepted and name.strip():
            self.queue=Path(name.strip()).expanduser()
            self.edited()
            self.preview()

    def stop_timers(self):
        self.timer.stop()
        self.debounce.stop()

    def pick_output(self):
        path=QFileDialog.getExistingDirectory(self,ui('Хранилище чисел и публикации сценариев'),self._start_directory())
        if path:
            self.destination=Path(path)
            self.status.setText(ui('Хранилище: ')+str(self.destination))

    def pick_donors(self):
        paths,_=QFileDialog.getOpenFileNames(self,ui('Закреплённые доноры CHECK'),'',ui('Донор CHECK (*.json)'))
        if paths:
            self.donors=paths;self.donor.setText(ui('CHECK · {0} наборов', (len(paths))));self.edited()

    def pick_reference(self):
        path,_=QFileDialog.getOpenFileName(self,ui('Закреплённый размерный референс TRAIN / calibration'),'',ui('Референс (*.json)'))
        if path:
            self.risk_reference=Path(path);self.preview_label.setText(ui('Размерный референс подключён.'));self.edited()

    def axis_config(self):
        return {k:w.currentData() for k,w in self.axes.items()}

    def config(self):
        r=self.axis_config();r['p16']='DROP_P16_BAD' if self.bad.isChecked() else 'ALL_IDS'
        r['censor']='DROP_CONFIRMED_CENSORED' if self.censor.isChecked() else 'KEEP'
        rules=self.risk.currentData();reference=read(self.risk_reference) if self.risk_reference else None
        r['risk']=R.profile(rules) if rules else None
        if r['risk'] and reference:r['risk']=sealed(dict(r['risk'],reference=reference))
        mode=self.mode.currentData()
        corr=dict(mode=mode)
        if mode==C.CHECK:
            require(self.donors,'SCENARIO_CHECK_DONOR',ui('Подключите закреплённый донор CHECK.'))
            corr['donors']=list(self.donors)
        elif mode in (C.USER,C.MANUAL):
            channels={}
            for t,widgets in self.inputs.items():
                values=[w.text().strip() for w in widgets]
                if not any(values[:3 if mode==C.USER else 2]):continue
                if mode==C.USER:
                    k=float(values[0])
                    channels[t]=dict(k=k,bounds=[float(values[1] or k),float(values[2] or k)])
                else:
                    channels[t]={k:[int(x) for x in value.split(',')] for k,value in zip(('u','m'),values[:2])}
            corr.update(reason=self.explanation.text().strip(),channels=channels)
            if self.archive.isChecked() and mode==C.USER:
                corr['archive_id']=(self.preview_data or {}).get('parent_id')
            corr=C.correction(corr)
        return dict(r,correction=corr)

    def preview(self):
        path=self.parent_snapshot or self.dialog.content or self.dialog.root
        require(path,'SCENARIO_PARENT',ui('Сначала откройте численную сводку Analysis.'))
        conf=self.axis_config();epoch=self.revision;queue=self.queue
        self.preview_label.setText(ui('Проверка файлов и расчёт физического состава…'))
        def display(value):
            if epoch!=self.revision:return
            self.parent_snapshot=Path(path);self.preview_data=value
            data=value['availability']
            self.binding.setText(ui('Снимок {0} · {1} сцен · {2} · n=1 · native RAW {3}/{4} · ткань {5}/{6}',
                                     (value['parent_id'][:16]), (value['summary']['E']), (value['environment']), (data['numeric_RAW_units']), (data['units']), (data['tissue_units']), (data['units'])))
            for key,choices in value['options'].items():
                box=self.axes[key];old=box.currentData();box.blockSignals(True)
                while box.count()>1:box.removeItem(1)
                for x in choices:box.addItem(x,x)
                box.setCurrentIndex(max(0,box.findData(old)));box.blockSignals(False)
            s=value['summary'];line=ui('{0} → {1} сцен', (s['B']), (s['retained'] if s['retained'] is not None else '—'))
            detail=join_text(' · ', (ui('{0} {1} мм³', (caption(k)), (formatted(value['removed'][k] / 1000000000.0)))
                for k in TARGETS if value['removed'].get(k,0)>0))
            self.preview_label.setText(line+ui(' · очередь {0} · явный KEEP {1} · P16 известно {2}/{3}', (s['T'] if s['T'] is not None else '—'), (s['K'] if s['K'] is not None else '—'), (s['P16_known']), (s['B']))
                +(' · '+reason(value['reason']) if value['reason'] else '')+(ui(' · убирается ')+detail if detail else ''))
            self.display_rows(value['rows'][:30],len(value['rows'])>30)
            self.preview_path=path;self.page_number=0;self._buttons()
        self._background(lambda:_preview(path,queue,conf),display,replace=True)

    def _buttons(self):
        if not hasattr(self,'save'):return
        busy=self.working() or getattr(self,'display_state',{}).get('state')=='RUNNING';source=bool(self.parent_snapshot or self.dialog.content)
        valid_input=self.mode.currentData()!=C.CHECK or bool(self.donors)
        if self.mode.currentData() in (C.USER,C.MANUAL):
            valid_input=bool(self.explanation.text().strip() and any(w[0].text().strip() for w in self.inputs.values()))
        self.save.setEnabled(source and not busy and valid_input);self.standard.setEnabled(source and not busy)
        self.preview_button.setEnabled(bool(source or self.dialog.root))
        self.pause.setEnabled(busy and bool(self.root));self.cancel.setEnabled(busy and bool(self.root))
        loading=getattr(self,'load_task',None)
        selectable=not busy and not (loading and loading.isRunning())
        for widget in (self.choose_parent,self.choose_queue,self.open_saved,self.storage):
            widget.setEnabled(selectable)
        self.recent.setEnabled(selectable and bool(self.destination or self.dialog.page.workspace))
        self.republish.setEnabled(not busy and bool(self.root and self.result_path==self.root
                                                    and (self.root/'locations.json').is_file()))

    def _output(self):
        if self.destination:return self.destination
        if self.dialog.page.workspace:return self.dialog.page.workspace.directory
        require(self.parent_snapshot,'SCENARIO_PUBLICATION_OUTPUT',ui('Выберите хранилище результата.'))
        return self.parent_snapshot.parent if self.parent_snapshot.name=='snapshot' else self.parent_snapshot

    def start(self,*,standard=False,resume=False,extend=False):
        require(not self.working(),'SCENARIO_RUNNING',ui('Дождитесь безопасной точки.'))
        self.publication_job=None;self.publication_tmp=None
        args=['-B','-m','czi_route.analysis_scenarios']
        if resume:
            require(self.root,'SCENARIO_ROOT',ui('Откройте сохранённый запуск.'))
            S.control(self.root,'RUN',extend_seconds=self.minutes.value()*60 if extend else None)
            args.extend(('--resume',str(self.root)))
        else:
            self.parent_snapshot=Path(self.parent_snapshot or self.dialog.content)
            conf=self.config() if not standard else None
            output=self._output();output.mkdir(parents=True,exist_ok=True)
            self.temporary=tempfile.TemporaryDirectory(prefix='compass-scenario-')
            scratch=Path(self.temporary.name);self.launch_file=scratch/'launch.json'
            self.root=None;self.publication_override=None
            args.extend(('--parent',str(self.parent_snapshot),'--output',str(output),'--seconds',
                         str(self.minutes.value()*60),'--prepared-path',str(self.launch_file)))
            prior=self.parent_snapshot/'publication'
            if not prior.is_dir() and self.parent_snapshot.name=='snapshot':prior=self.parent_snapshot.parent/'publication'
            if (prior/'publication.json').is_file():args.extend(('--parent-publication',str(prior)))
            if self.queue:args.extend(('--queue',str(self.queue)))
            if standard:args.append('--standard')
            else:
                path=scratch/'configs.json';label=S.LABELS[conf['scene_rule']]+' · '+conf['domain']
                if conf['risk']:label+=ui(' · риск')
                if conf['p16']!='ALL_IDS':label+=ui(' · без BAD')
                if conf['censor']!='KEEP':label+=ui(' · без усечения')
                if conf['depth']==DEPTHS[1]:label+=ui(' · 40 мкм')
                if conf['correction']['mode']!=C.OFF:label+=' · '+MODE_LABELS[conf['correction']['mode']]
                old=[] if not self.result or self.result['parent']['snapshot_id']!=(self.preview_data or {}).get('parent_id') else [
                    [r['label'],{k:r['recipe'][k] for k in S.BASE}] for r in self.result['recipes']]
                atomic_json(path,[*old,[label,conf]]);args.extend(('--configs',str(path)))
        self._launch(args,ui('Запуск фонового расчёта.'))

    def start_publication(self):
        require(not self.working(),'SCENARIO_RUNNING',ui('Дождитесь безопасной точки.'))
        require(self.root and self.result_path==self.root,'SCENARIO_ROOT',ui('Откройте закреплённый численный запуск.'))
        self.publication_override=self.publication
        self.publication_tmp=tempfile.TemporaryDirectory(prefix='compass-publication-')
        self.publication_job=Path(self.publication_tmp.name)
        atomic_json(self.publication_job/'control.json',dict(intent='RUN'))
        args=['-B','-m','czi_route.analysis_scenario_report','--numeric-run',str(self.root),
              '--output',str(self._output()),'--job',str(self.publication_job),'--seconds',str(self.minutes.value()*60)]
        self._launch(args,ui('Проверка сохранённых чисел перед сборкой HTML и PDF…'))

    def _launch(self,args,status):
        self.error.clear();self.process_text=''
        env=QProcessEnvironment.systemEnvironment()
        for k,v in dict(PYTHONPATH=str(Path(__file__).resolve().parent.parent),QT_QPA_PLATFORM='offscreen',
                        OMP_NUM_THREADS='1',OPENBLAS_NUM_THREADS='1',PYTHONNOUSERSITE='1').items():env.insert(k,v)
        self.process.setProcessEnvironment(env);self.process.start(sys.executable,args)
        self.display_state={};self.status.setText(status);self.progress.setRange(0,0);self._buttons()

    def log(self):
        self.process_text=(getattr(self,'process_text','')+bytes(self.process.readAllStandardOutput()).decode(errors='replace'))[-10000:]

    def finished(self,code,*_):
        self.poll()
        if code:self.error.setText(getattr(self,'process_text','').strip().split('\n')[-1] or ui('Расчёт завершился с ошибкой.'))

    def intent(self,value):
        if self.publication_job:
            if self.working():atomic_json(self.publication_job/'control.json',dict(intent=value))
        elif self.root:S.control(self.root,value)
        self.poll()

    def poll(self):
        launch=getattr(self,'launch_file',None)
        if not self.root and launch and launch.is_file():
            self.root=Path(read(launch)['root']);self.launch_file=None
        state={}
        state_root=self.publication_job or self.root
        if state_root and (state_root/'state.json').is_file():
            try:state=D.status(state_root)
            except (OSError,RouteError) as e:self.error.setText(diagnostic(e))
        if state and state!=getattr(self,'display_state',None):
            self.display_state=state
            self.progress.setRange(0,max(1,state.get('expected',1)));self.progress.setValue(state.get('completed',0))
            detail=reason(state['reason']) if state.get('reason') else None
            self.status.setText(join_text(' · ', (filter(None,(STATES.get(state['state'],state['state']),
                PHASES.get(state.get('phase')),detail)))))
        busy=self.working() or state.get('state')=='RUNNING'
        if self.root and (self.root/'numeric/scenarios.json').is_file() and self.result_path!=self.root:
            self.load_result(self.root)
        resumable=bool(not self.publication_job and self.root and not busy and
                       state.get('state') in ('READY','PAUSED','INTERRUPTED','ERROR','NUMERIC_READY'))
        self._buttons();self.resume.setEnabled(resumable);self.extend.setEnabled(resumable)
        reported=Path(state['publication_path']) if state.get('publication_path') else None
        if self.publication_job and reported:self.publication_override=reported
        self.publication=self.publication_override or reported or (self.root/'publication' if self.root else None)
        public=bool(self.publication and (self.publication/'publication.json').is_file())
        self.html.setEnabled(public);self.pdf.setEnabled(public)

    def open_latest(self):
        workspace=self.dialog.page.workspace
        storage=self.destination or (workspace.directory if workspace else None)
        require(storage,'SCENARIO_ROOT',ui('Откройте проект со сценариями или выберите хранилище.'))
        location=Path(storage)/'scenario_runs'
        def load():
            pointer=location/'latest-scenarios.json'
            revised=Path(storage)/'scenario_publications/latest.json'
            if revised.is_file() and (not pointer.is_file() or revised.stat().st_mtime_ns>=pointer.stat().st_mtime_ns):
                from .analysis_scenario_report import latest_saved
                return latest_saved(storage)
            require(pointer.is_file(),'SCENARIO_ROOT',ui('В хранилище проекта пока нет опубликованного сценария.'))
            from .analysis_scenario_report import read_publication
            p=read(pointer);candidate=inside(location,p['run_id'])
            require(read_publication(candidate,verify=False)['id']==p['publication_id'],
                    'SCENARIO_PUBLICATION_CLOSURE',ui('Указатель последней публикации устарел.'))
            return candidate,None
        self._background(load,lambda opened:self.set_root(*opened),replace=True)

    def open(self):
        selected=QFileDialog.getExistingDirectory(self,ui('Корень сохранённых сценариев или numeric'),
                                                 self._start_directory())
        if selected:
            path=Path(selected)
            if (path/'latest-scenarios.json').is_file():path=inside(path,read(path/'latest-scenarios.json')['run_id'])
            if path.name in ('numeric','publication'):path=path.parent
            require((path/'numeric/scenarios.json').is_file() or (path/'request.json').is_file() or
                    (path/'publication/publication.json').is_file(),
                    'SCENARIO_ROOT',ui('В этом каталоге нет сохранённого сценария.'))
            self.set_root(path)

    def set_root(self,path,publication=None):
        self.revision+=1
        self.publication_job=None;self.publication_tmp=None;self.publication_override=publication
        self.result=None;self.result_path=None;self.parent_snapshot=None
        self.preview_data=None;self.preview_path=None;self.preview_label.clear()
        self.a.clear();self.b.clear();self.display_rows([],False)
        self.root=Path(path);self.launch_file=None;self.display_state={}
        if (self.root/'locations.json').is_file():
            p=Path(read(self.root/'locations.json')['parent'])
            if (p/'snapshot.json').is_file():self.parent_snapshot=p
        self.binding.setText(ui('Проверка сохранённого запуска…') if (self.root/'numeric').is_dir()
                             else ui('Автономная публикация сценариев'))
        self.status.clear();self.progress.setRange(0,1);self.progress.setValue(0)
        self.poll()

    def load_result(self,root):
        if getattr(self,'loading_root',None)==root:return
        self.loading_root=root
        def load():
            folder,v=S.read_scenarios(root)
            return dict(v,recipes=list(S.rows(folder,v,'SCENARIO_RECIPES')))
        def display(v):
            self.loading_root=None
            if self.root!=root:return
            self.result_path=root;self.result=v
            self.binding.setText(ui('Сценарии {0} · {1} сцен · {2} поканальных единиц · {3} ID', (v['id'][:16]), (v['scenes']), (v['units']), (v['objects'])))
            for w in (self.a,self.b):
                w.blockSignals(True);w.clear()
                for r in v['recipes']:w.addItem(r['label'],r['scenario_id'])
                w.blockSignals(False)
            self.b.setCurrentIndex(max(0,self.b.count()-1))
            self.preview_path=None;self.reset_query();self._buttons()
        self.load_task=Task(load,self);self.load_task.done.connect(display)
        self.load_task.failed.connect(self.background_error);self.load_task.start()

    def reset_query(self,*_):
        self.preview_path=None;self.page_number=0;self.query()

    def move(self,step):
        self.page_number=max(0,self.page_number+step)
        if self.preview_path and self.preview_data:
            rows=self.preview_data['rows'];i=self.page_number*30
            self.display_rows(rows[i:i+30],len(rows)>i+30)
        else:self.query()

    def query(self):
        if not self.result_path:return
        root=self.result_path;name=self.tables.currentData();sid=self.a.currentData()
        target=self.target.currentData();needle=self.search.text().strip().casefold();page=self.page_number
        self.revision+=1;rev=self.revision
        self._background(lambda:_query(root,name,{sid} if sid else None,target,needle,page),
            lambda result:self.display_rows(*result) if self.revision==rev else None,replace=True)

    def display_rows(self,rows,more):
        self.current_rows=rows;self.table.setRowCount(len(rows))
        for i,r in enumerate(rows):
            mid=r.get('metric_id') or r.get('feature_id') or r.get('domain') or r.get('label') or r.get('decision')
            value=r.get('value',r.get('N_scenario',r.get('delta',r.get('id',r.get('included')))))
            state=r.get('state')
            if 'object_key' in r and 'included' in r:
                state=ui('Сохранён') if r['included'] is True else ui('Вне сценария') if r['included'] is False else state
            fields=(join_text(' · ', (str(x) for x in (caption(r['target']) if r.get('target') else None,r.get('scene_id')) if x)),
                    METRIC_CAPTIONS.get(mid,mid),formatted(value) if type(value) is float else value,
                    join_text(' · ', (x for x in (formatted(r.get('denominator')),r.get('family')) if x)),
                    state,reason(r.get('reason')))
            for j,v in enumerate(fields):self.table.setItem(i,j,QTableWidgetItem('—' if v is None else str(v)))
        self.previous.setEnabled(self.page_number>0);self.next.setEnabled(more)
        if rows:self.table.selectRow(0);self.selected(0)
        else:self.selected(-1)

    def compare(self):
        root=self.result_path;a,b=self.a.currentData(),self.b.currentData()
        require(root and a and b,'SCENARIO_CONTRAST',ui('Откройте два закреплённых рецепта.'))
        self.revision+=1;rev=self.revision
        self._background(lambda:list(islice(_comparison(root,a,b),60)),
            lambda rows:self.display_rows(rows,False) if rev==self.revision else None,replace=True)

    def selected(self,row,*_):
        item=self.current_rows[row] if 0<=row<len(self.current_rows) else {}
        self.detail.setPlainText(json.dumps(item,ensure_ascii=False,indent=2) if item else '')
        self.inspector.setEnabled(bool(self.parent_snapshot and (item.get('source_unit_key') or item.get('unit_key'))))

    def inspect(self):
        row=self.table.currentRow()
        if not 0<=row<len(self.current_rows):return
        item=self.current_rows[row]
        self.error.clear()
        self.dialog.open_reference(item.get('unit_key') or item.get('source_unit_key'),item.get('object_key'),
                                   self.parent_snapshot,feedback=self.error)

    def report(self,kind):
        if not self.publication:return
        root=self.publication.parent
        from .analysis_scenario_report import read_publication
        def load():
            bundle=read_publication(root)
            return root/'publication'/bundle[kind]
        def display(path):
            if self.publication!=root/'publication':return
            from .analysis_dataset_ui import PdfWindow, ReportWindow
            try:window=ReportWindow(path,self.dialog,root,inspection_root=self.parent_snapshot) if kind=='HTML' else PdfWindow(path,self.dialog)
            except ImportError:
                require(QDesktopServices.openUrl(QUrl.fromLocalFile(str(path))),'SCENARIO_OPEN',ui('Не удалось открыть отчёт.'))
                return
            self.dialog.page.dialogs.append(window);window.show()
        self._background(load,display,replace=True)
