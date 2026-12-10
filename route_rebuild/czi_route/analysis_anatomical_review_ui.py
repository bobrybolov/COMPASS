"""AQ02 desktop wizard: explicit profile, scene-only review, independent overlay."""
from __future__ import annotations

from copy import deepcopy
from pathlib import Path
from threading import Event
import math,time

from PySide6.QtCore import Qt, QTimer, Signal, QRectF, QPointF, QSignalBlocker
from PySide6.QtGui import QColor,QPainter,QPen,QBrush
from PySide6.QtWidgets import QVBoxLayout,QHBoxLayout,QHeaderView,QSplitter,QScrollArea,QAbstractItemView
from .qt_text import (QDialog,QWidget,QLabel,QPushButton,QComboBox,QLineEdit,QSpinBox,QDoubleSpinBox,
    QCheckBox,QGroupBox,QFormLayout,QTabWidget,QTableWidget,QTableWidgetItem,QPlainTextEdit,QFileDialog,
    QMessageBox,QProgressBar,display,text_value)
from .ui_text import ui,join_text,diagnostic
from .adaptive_ui import Task
from .route_layout import fit_available,guard_form_wheels,compact_combo
from .core import Cancelled,RouteError
from . import analysis_anatomical_review as R
from .analysis_anatomical_review_sources import scene_record,inspection
from .analysis_anatomical_qc_contracts import DEFAULTS,GROUPINGS,TARGETS,make_profile
from .ui_language import application_language,LanguageSelector

CHANNELS={'488_soma':'AF488 · TH','647_soma':'AF647 · NeuN','DAPI_nucleus':'DAPI'}
REASONS={
 'FEW_CORE_ANCHORS':ui('Мало CORE-якорей'), 'SPARSE_SUPPORT':ui('Редкая геометрическая опора'),
 'CROWDED_SHORT_SMALL':ui('Скученные короткие мелкие маски'), 'WEAK_NATIVE_SIGNAL':ui('Слабый native контраст'),
 'LIKELY_OUTSIDE_TARGET_REGION':ui('Вероятно вне целевой зоны по RAW и маскам'),
 'INSUFFICIENT_TARGET_REPRESENTATION':ui('Недостаточная представленность целевого канала'),
 'PROBABLE_FRAGMENTATION':ui('Вероятная фрагментация'),
 'TECHNICAL_ACQUISITION_ARTIFACT':ui('Технический артефакт съёмки'),
 'TECHNICAL_SEGMENTATION_DEFECT':ui('Технический дефект сегментации'),
 'OTHER_JUSTIFIED_EXCLUSION':ui('Другое обоснованное исключение'),
 'NOT_REVIEWED_RETAINED':ui('Не просмотрена · сохранена'), 'VISUALLY_RETAINED':ui('Просмотрена · оставить'),
 'MANUAL_REVIEW_PENDING':ui('На рассмотрении'), 'MISSING_CHANNEL':ui('Канал отсутствует'),
 'BLOCKED_INPUT':ui('Ошибка входа'), 'SELECTED_VARIANT_NOT_RETURNED':ui('Выбранные маски не получены'),
 'VALID_EMPTY':ui('Валидная пустая CORE-маска'), 'VALID_ZERO':ui('Валидный ноль'), 'OBSERVED':ui('Наблюдается'),
 'DRAFT':ui('Черновик QC'), 'CONFIRMED':ui('Подтверждённая редакция'),
 'NOT_AVAILABLE':ui('Недоступно'), 'UNAVAILABLE':ui('Недоступно'), 'PARTIAL':ui('Частичное покрытие'),
 'EMPTY_SELECTION':ui('Пустой состав'), 'INCLUDE':ui('Оставить сцену'), 'EXCLUDE':ui('Исключена из выборки'),
 'REVIEW':ui('Ожидает решения'), 'AUTOMATED_ENGINEERING_REVIEW':ui('Инженерная проверка'),
 'OPERATOR_CONFIRMED':ui('Подтверждено оператором'), 'ANATOMY_UNVERIFIED':ui('Анатомия не подтверждена'),
 'COMPARISON_GROUP_TOO_SMALL':ui('Менее 20 сопоставимых сцен'),
 'NATIVE_CONTRAST_COVERAGE_INADEQUATE':ui('Недостаточный охват измеренного контраста'),
 'NO_COMPLETE_CORE_OBJECTS':ui('Нет полных CORE-объектов'), 'NO_VALID_NATIVE_CONTRAST':ui('Нет валидного native контраста'),
 'NO_COMPATIBLE_CHANNEL_IN_GROUP':ui('Нет совместимого канала в выпуске'),
 'AMBIGUOUS_CHANNEL_RELEASE':ui('Неоднозначный выпуск канала'),
 'INCOMPLETE_CHANNEL_COVERAGE':ui('Неполное покрытие канала'),
 'NATIVE_RAW_NOT_AVAILABLE':ui('Нет исходного native raw'),
}
FILTER_LABELS={'QUEUE':ui('Очередь анатомического QC'), 'ALL':ui('Все сцены'), 'MULTIPLE':ui('Несколько оснований'),
 'MANUAL':ui('Ручные отметки'), 'BLOCKED':ui('Ошибки входа'), 'UNRESOLVED':ui('Нерешённые сцены'),
 'EXCLUDED':ui('Подтверждённые исключения'), **{k:REASONS[k] for k in R.FILTERS if k in REASONS}}
GROUP_LABELS={'ACQUISITION_STRATIFIED':ui('Сопоставимая съёмка и геометрия'),
 'ACQUISITION_ANATOMY_STRATIFIED':ui('Съёмка, геометрия и зарегистрированная страта'),
 'PROJECT_REPLAY':ui('Исследовательское ранжирование внутри проекта')}
THRESHOLD_LABELS={
 'z_min':ui('Минимум приобретённых Z-слоёв'), 'V_min_um3':ui('Минимальный объём, мкм³'),
 'radius_um':ui('Радиус соседства, мкм'), 'n_min':ui('Минимум CORE-якорей'), 'G_max':ui('Максимум геометрически опорных объектов'),
 'p':ui('Порог нижнего ранга U'), 'S_min':ui('Минимальная доля коротких и мелких'),
 'F_min':ui('Минимальная доля скученных фрагментов'), 'c_min':ui('Порог native контраста C'),
 'L_min':ui('Минимальная доля слабого контраста'), 'K_min':ui('Минимум валидных C'),
 'coverage_min':ui('Минимальный охват полных объектов')}
FEATURE_LABELS={'N_anchor':ui('CORE-якори'), 'N_intersect':ui('ID, пересекающие CORE'), 'N_complete':ui('Полные CORE-объекты'),
 'N_censored':ui('Усечённые CORE-якори'), 'N_anchor_only':ui('Якорь без пересечения CORE'), 'V_core_um3':ui('Наблюдаемый CORE, мкм³'),
 'V_mask_core_um3':ui('Объём масок в CORE, мкм³'), 'rho':ui('Плотность якорей, мм⁻³'), 'U':ui('Занятость U'),
 'G':ui('Геометрическая опора G'), 'S':ui('Короткие и мелкие S'), 'F':ui('Скученные F'), 'K':ui('Валидный native C, K'),
 'L':ui('Слабый контраст L'), 'coverage_complete':ui('Охват полных объектов'), 'coverage_anchors':ui('Охват всех якорей'),
 'C_median':ui('Медиана C'), 'q_raw_median':ui('Медиана native q_raw'), 'q_net_median':ui('Медиана native q_net'),
 'RAW_range':ui('Диапазон RAW P95−P10'), 'rank':ui('Ранг занятости U')}


def reason(value):return REASONS.get(value,value or '—')
def num(v):return '—' if v is None else f'{v:.6g}' if type(v) is float else str(v)
def percent(v):return '—' if v is None else f'{100*v:.1f}%'
class CompactNumber(QDoubleSpinBox):
    def textFromValue(self,value):
        loc=self.locale();text=loc.toString(value,'f',self.decimals())
        return text.rstrip(loc.zeroDigit()).rstrip(loc.decimalPoint()) if loc.decimalPoint() in text else text


def add_table(headers,*,selection=True):
    w=QTableWidget(0,len(headers));w.setHorizontalHeaderLabels(headers);w.setEditTriggers(QAbstractItemView.NoEditTriggers);w.setSelectionBehavior(QAbstractItemView.SelectRows);w.setSelectionMode(QAbstractItemView.ExtendedSelection if selection else QAbstractItemView.SingleSelection)
    w.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeToContents);w.horizontalHeader().setStretchLastSection(True)
    return w


def fill(w,rows):
    w.setUpdatesEnabled(False)
    try:
        w.setRowCount(len(rows))
        for i,row in enumerate(rows):
            for j,value in enumerate(row):w.setItem(i,j,QTableWidgetItem(text_value(value)))
    finally:w.setUpdatesEnabled(True)


class ReviewCharts(QWidget):
    """Small, offline, translated plots from the exact current overlay rows."""
    def __init__(self,parent=None):
        super().__init__(parent);self.data=None;self.setMinimumHeight(335);application_language().language_changed.connect(self.update)
    def set_data(self,q,summary,rows):self.data=(q,summary,{r['scene_id']:r for r in rows});self.update()
    def paintEvent(self,event):
        super().paintEvent(event)
        if not self.data:return
        q,summary,decisions=self.data;p=QPainter(self);p.setRenderHint(QPainter.Antialiasing);p.fillRect(self.rect(),QColor('#f6f8fa'))
        w=self.width()/3;h=self.height()/2
        def panel(i,title):
            left=(i%3)*w+4;top=(i//3)*h+4;r=QRectF(left,top,w-8,h-8)
            p.setPen(QPen(QColor('#d5dfe4')));p.setBrush(QBrush(QColor('#ffffff')));p.drawRoundedRect(r,5,5)
            p.setPen(QColor('#214552'));p.drawText(QRectF(left+8,top+4,w-22,25),Qt.AlignLeft|Qt.AlignVCenter,display(title))
            return QRectF(left+72,top+32,max(15,w-96),max(15,h-73))
        def axes(r,xlo,xhi,ylo,yhi,xlabel,ylabel):
            p.setPen(QColor('#80939c'));p.drawLine(r.bottomLeft(),r.bottomRight());p.drawLine(r.bottomLeft(),r.topLeft());p.setPen(QColor('#38515b'))
            p.drawText(QRectF(r.left()-70,r.top()-7,68,15),Qt.AlignRight,num(yhi));p.drawText(QRectF(r.left()-70,r.bottom()-8,68,15),Qt.AlignRight,num(ylo))
            p.drawText(QRectF(r.left(),r.bottom()+2,45,14),Qt.AlignLeft,num(xlo));p.drawText(QRectF(r.right()-45,r.bottom()+2,45,14),Qt.AlignRight,num(xhi))
            p.drawText(QRectF(r.left(),r.bottom()+17,r.width(),15),Qt.AlignCenter,display(xlabel))
        def scatter(i,title,xkey,ykey,xlabel,ylabel,limitx=None,limity=None):
            r=panel(i,title);values=[]
            for row in q['rows']:
                f=row['features'];x=f[xkey]['value'];y=f[ykey]['value']
                if x is not None and y is not None:values.append((x,y,row['scene_id']))
            if not values:
                p.drawText(r,Qt.AlignCenter,display(ui('Нет доступных пар')));return
            xs=[v[0] for v in values];ys=[v[1] for v in values];xlo,xhi=limitx or (min(0,min(xs)),max(xs));ylo,yhi=limity or (min(0,min(ys)),max(ys))
            xhi=xhi if xhi>xlo else xlo+1;yhi=yhi if yhi>ylo else ylo+1;axes(r,xlo,xhi,ylo,yhi,xlabel,ylabel)
            # Exact coincidences share one marker: sector angles encode the
            # decision counts, rather than overpainting or moving observations.
            coincident={}
            for x,y,scene in values:
                d=decisions[scene]['decision'];col='#c65b38' if d=='EXCLUDE' or scene in summary['baseline_excluded_scenes'] else '#9da8ad' if d=='REVIEW' else '#177c78'
                counts=coincident.setdefault((x,y),{});counts[col]=counts.get(col,0)+1
            for (x,y),counts in coincident.items():
                xx=r.left()+(x-xlo)/(xhi-xlo)*r.width();yy=r.bottom()-(y-ylo)/(yhi-ylo)*r.height()
                total=sum(counts.values());radius=3 if total==1 else min(8,4+math.log2(total));rect=QRectF(xx-radius,yy-radius,2*radius,2*radius)
                start=0;seen=0
                for col,n in sorted(counts.items()):
                    seen+=n;end=round(5760*seen/total);p.setPen(Qt.NoPen);p.setBrush(QColor(col));p.drawPie(rect,start,end-start);start=end
                if total>1:
                    p.setPen(QColor('#38515b'));width=35;left=xx+radius+2 if xx+radius+width<r.right() else xx-radius-width-2
                    p.drawText(QRectF(left,yy-9,width,16),Qt.AlignCenter,str(total))
            p.setPen(QColor('#546e79'));p.drawText(QRectF(r.left(),r.top()-15,r.width(),15),Qt.AlignRight,str(len(values))+'/'+str(len(q['rows']))+' · '+display(ylabel))
        scatter(0,ui('Занятость U / опора G'),'U','G','U','G',(0,1))
        scatter(1,ui('Короткие / скученные маски'),'S','F','S','F',(0,1),(0,1))
        scatter(2,ui('Контраст и охват'),'coverage_complete','C_median',ui('Охват'),'C',(0,1))
        def paired(i,title,items):
            r=panel(i,title);vs=[v for _,a,b in items for v in (a,b) if v is not None];mx=max([0,*vs]);mx=mx if mx>0 else 1
            p.setPen(QColor('#80939c'));p.drawLine(r.bottomLeft(),r.bottomRight());p.drawText(QRectF(r.left()-70,r.top()-8,68,16),Qt.AlignRight,num(mx));step=r.width()/max(1,len(items));bw=min(18,step*.33)
            for j,(label,a,b) in enumerate(items):
                x=r.left()+j*step+step/2
                for off,v,col in [(-bw,a,'#9db1c6'),(0,b,'#177c78')]:
                    p.setPen(Qt.NoPen);p.setBrush(QColor(col))
                    if v is not None:p.drawRect(QRectF(x+off,r.bottom()-v/mx*r.height(),bw,max(0.5,v/mx*r.height())))
                    else:p.setPen(QColor('#63717c'));p.drawText(QRectF(x+off,r.bottom()-18,bw,16),Qt.AlignCenter,'—')
                p.setPen(QColor('#38515b'));p.drawText(QRectF(x-step/2,r.bottom()+2,step,15),Qt.AlignCenter,str(label)[:12])
            p.setPen(QColor('#546e79'));p.drawText(QRectF(r.left(),r.bottom()+17,r.width(),16),Qt.AlignCenter,display(ui('Исходный / выбранный')))
        paired(3,ui('Плотность якорей, мм⁻³'),[(CHANNELS[r['target']].split('·')[-1].strip(),r['baseline']['rho_per_mm3'],r['anatomical_selected']['rho_per_mm3']) for r in summary['channels']])
        section_title=ui('Состав по срезам')
        if len(summary['sections'])>8:section_title=display(section_title)+f" (8/{len(summary['sections'])})"
        paired(4,section_title,[((s['section'] or display(ui('Неизвестно')))+((' '+s['side']) if s['side'] else ''),s['baseline'],s['selected']) for s in summary['sections'][:8]])
        r=panel(5,ui('Состав сцен'));tot=len(q['rows']);pairs=[(ui('Исходный'),len(summary['baseline_included_scenes'])),(ui('Выбранный'),len(summary['effective_included_scenes'])),(ui('Исключено новым QC'),len(summary['anatomical_excluded_scenes'])),(ui('Нерешённые'),summary['unresolved_scenes'])]
        for j,(label,v) in enumerate(pairs):
            yy=r.top()+j*(r.height()/4);p.setPen(QColor('#38515b'));p.drawText(QRectF(r.left()-25,yy,r.width()+25,16),Qt.AlignLeft,display(label)+' · '+str(v)+'/'+str(tot));p.fillRect(QRectF(r.left()-25,yy+16,(r.width()+25)*v/max(1,tot),5),QColor('#177c78' if j<2 else '#c65b38'))
        p.end()


class AnatomicalSceneQCDialog(QDialog):
    progressPosted=Signal(object)
    def __init__(self,root,parent=None,*,preferred_cohort=None,actor=None,project_label=None):
        super().__init__(parent);self.root=Path(root).resolve();self.preferred_cohort=preferred_cohort
        self.catalog=None;self.bundle=None;self.rows={};self.nav=None;self.evidence=None;self.task=None;self.cancel_event=None;self.viewer=None
        self.dirty=False;self.evidence_cache={};self.current_fresh=False;self.close_pending=False;self.restoring=False;self.frozen_profile=None;self.train=None
        self.setObjectName('anatomical-scene-qc');self.setProperty('compassLiveTranslation',True);self.setWindowTitle(ui('COMPASS · Анатомический QC сцен'))
        layout=QVBoxLayout(self);note=QLabel(((project_label+'\n') if project_label else '')+ui('Диагностическая выборка целых сцен · действует на все каналы. Не заменяет технический QC AF488, маски или утверждённый отчёт. ANATOMY_UNVERIFIED.'));note.setWordWrap(True);note.setStyleSheet('background:#eaf3f3;padding:8px');layout.addWidget(note)
        self.tabs=QTabWidget();layout.addWidget(self.tabs,1);self._source_tab();self._review_tab(actor);self._confirm_tab()
        self.status=QLabel(ui('Проверяется рабочий запуск…'));self.status.setWordWrap(True);layout.addWidget(self.status)
        self.progress=QProgressBar();self.progress.setVisible(False);layout.addWidget(self.progress)
        actions=QHBoxLayout();self.stop=QPushButton(ui('Пауза подготовки'));self.stop.setObjectName('aqPause');self.save=QPushButton(ui('Сохранить черновик'));self.save.setObjectName('aqSaveDraft');self.approve=QPushButton(ui('Подтвердить редакцию'));self.approve.setObjectName('aqConfirm');self.transfer=QPushButton(ui('Передать в MARIA…'));self.transfer.setObjectName('aq03FromSelection');self.close_btn=QPushButton(ui('Закрыть'))
        for w in (self.stop,self.save,self.approve,self.transfer):actions.addWidget(w)
        actions.addStretch();self.language=LanguageSelector(application_language());actions.addWidget(self.language);actions.addWidget(self.close_btn);layout.addLayout(actions)
        self.stop.clicked.connect(self.cancel_task);self.save.clicked.connect(lambda:self.safe(lambda:self.write(False)));self.approve.clicked.connect(lambda:self.safe(lambda:self.write(True)));self.close_btn.clicked.connect(self.close);self.transfer.clicked.connect(lambda:self.safe(self.open_transfer))
        self.progressPosted.connect(self.on_progress);fit_available(self,1450,920);guard_form_wheels(self)
        self.update_actions();QTimer.singleShot(0,lambda:self.start_task(lambda boundary:R.catalogue(self.root),self.catalog_ready))

    def _source_tab(self):
        pane=QWidget();scroll=QScrollArea();scroll.setWidgetResizable(True);scroll.setWidget(pane);self.tabs.addTab(scroll,ui('1 · Источники и профиль'));v=QVBoxLayout(pane)
        form=QFormLayout();v.addLayout(form);self.generation=QComboBox();self.generation.setObjectName('aqGeneration');self.channel=QComboBox();self.channel.setObjectName('aqChannel')
        for k in TARGETS:self.channel.addItem(CHANNELS[k],k)
        self.variant=QComboBox();self.variant.setObjectName('aqVariant');self.baseline=QComboBox();self.baseline.setObjectName('aqBaseline')
        for label,widget in ((ui('Поколение масок'),self.generation),(ui('Приоритетный канал'),self.channel),(ui('Вариант масок'),self.variant),(ui('Исходный состав B'),self.baseline)):
            form.addRow(label,widget);compact_combo(widget,38)
        self.source_info=QLabel();self.source_info.setWordWrap(True);v.addWidget(self.source_info)
        box=QGroupBox(ui('Профиль диагностики · PROVISIONAL'));bv=QVBoxLayout(box);v.addWidget(box)
        line=QHBoxLayout();self.profiles=QComboBox();self.profiles.setObjectName('aqProfiles');line.addWidget(self.profiles,1);self.reuse_profile=QPushButton(ui('Загрузить профиль'));line.addWidget(self.reuse_profile);bv.addLayout(line)
        self.grouping=QComboBox();self.grouping.setObjectName('aqGrouping')
        for k in GROUPINGS:self.grouping.addItem(GROUP_LABELS[k],k)
        bv.addWidget(self.grouping);self.fields={};forms=QHBoxLayout();left=QFormLayout();right=QFormLayout();forms.addLayout(left);forms.addLayout(right);bv.addLayout(forms)
        for i,(key,value) in enumerate(DEFAULTS.items()):
            if type(value) is int:
                field=QSpinBox();field.setRange(0 if key=='G_max' else 1,1000000)
            else:
                field=CompactNumber();field.setDecimals(10);field.setRange(1e-8 if key in ('V_min_um3','radius_um','p') else -1e9 if key=='c_min' else 0,.5 if key=='p' else 1 if key in ('S_min','F_min','L_min','coverage_min') else 1e12);field.setSingleStep(.05 if key in ('p','S_min','F_min','L_min','coverage_min') else 1)
            field.setObjectName('aqThreshold_'+key);field.setValue(value);self.fields[key]=field;(left if i<6 else right).addRow(THRESHOLD_LABELS[key],field);field.valueChanged.connect(self.form_changed)
        self.z_ack=QCheckBox(ui('Я проверил полный набор порогов для данного приобретённого Z-шага'));self.z_ack.setObjectName('aqZConfirm');bv.addWidget(self.z_ack)
        explanation=QLabel(ui('G: число полных CORE-объектов с достаточным объёмом и числом занятых приобретённых Z. S и F: доли среди полных объектов; C: native RAW относительно локального фона. Порог TH для другого канала не квалифицирован. CHECK не используется.'));explanation.setWordWrap(True);bv.addWidget(explanation)
        tr=QHBoxLayout();self.train_btn=QPushButton(ui('Выбрать закреплённые TRAIN…'));self.train_btn.setObjectName('aqTrain');self.train_use=QPushButton(ui('Предложение TRAIN Q10 → порог объёма'));self.train_clear=QPushButton(ui('Без TRAIN'));tr.addWidget(self.train_btn);tr.addWidget(self.train_use);tr.addWidget(self.train_clear);bv.addLayout(tr)
        self.train_info=QLabel(ui('TRAIN-основание не приложено.'));self.train_info.setWordWrap(True);bv.addWidget(self.train_info)
        controls=QHBoxLayout();self.freeze=QPushButton(ui('Сохранить профиль'));self.freeze.setObjectName('aqFreezeProfile');self.preview=QPushButton(ui('Предпросмотр очереди'));self.preview.setObjectName('aqPreview');self.prepare=QPushButton(ui('Подготовить очередь'));self.prepare.setObjectName('aqPrepare');
        for w in (self.freeze,self.preview,self.prepare):controls.addWidget(w)
        bv.addLayout(controls);self.profile_info=QLabel();self.profile_info.setWordWrap(True);bv.addWidget(self.profile_info)
        saved=QHBoxLayout();self.drafts=QComboBox();self.drafts.setObjectName('aqDrafts');saved.addWidget(self.drafts,1);self.open_saved=QPushButton(ui('Открыть сохранённую редакцию'));self.open_saved.setObjectName('aqOpenSaved');saved.addWidget(self.open_saved);self.new_from=QPushButton(ui('Новый черновик из подтверждённой редакции'));saved.addWidget(self.new_from);v.addLayout(saved);v.addStretch()
        self.generation.currentIndexChanged.connect(self.options_changed);self.channel.currentIndexChanged.connect(self.options_changed);self.variant.currentIndexChanged.connect(self.variant_changed)
        self.grouping.currentIndexChanged.connect(self.form_changed);self.z_ack.toggled.connect(self.update_actions);self.reuse_profile.clicked.connect(lambda:self.safe(self.load_profile))
        self.freeze.clicked.connect(lambda:self.safe(self.freeze_profile));self.preview.clicked.connect(lambda:self.safe(lambda:self.prepare_queue(True)));self.prepare.clicked.connect(lambda:self.safe(lambda:self.prepare_queue(False)))
        self.train_btn.clicked.connect(lambda:self.safe(self.choose_train));self.train_use.clicked.connect(self.use_train);self.train_clear.clicked.connect(lambda:self.set_train(None));self.open_saved.clicked.connect(lambda:self.safe(self.restore_draft));self.new_from.clicked.connect(lambda:self.safe(self.clone_selection))

    def _review_tab(self,actor):
        pane=QWidget();self.tabs.addTab(pane,ui('2 · Просмотр сцен'));v=QVBoxLayout(pane)
        bar=QHBoxLayout();self.filter=QComboBox();self.filter.setObjectName('aqFilter');
        for k in R.FILTERS:self.filter.addItem(FILTER_LABELS[k],k)
        self.next=QPushButton(ui('Следующая нерешённая'));self.next.setObjectName('aqNext');self.manual=QPushButton(ui('Добавить ручную отметку'));self.manual.setObjectName('aqManual');self.author=QLineEdit(actor or '');self.author.setObjectName('aqAuthor');self.author.setPlaceholderText(ui('Автор решений'))
        for w in (self.filter,self.next,self.manual,self.author):bar.addWidget(w,1 if w is self.author else 0)
        v.addLayout(bar);split=QSplitter(Qt.Horizontal);v.addWidget(split,1)
        self.table=add_table([ui('Сцена / источник'),ui('Решение'),ui('Основания'),ui('Срез / сторона'),'N','G','U','p','S / F','C / L',ui('Охват')]);self.table.setObjectName('aqSceneTable');split.addWidget(self.table)
        card=QWidget();cv=QVBoxLayout(card);split.addWidget(card);split.setStretchFactor(0,3);split.setStretchFactor(1,2);split.setSizes([840,540]);self.table.horizontalHeader().setSectionResizeMode(QHeaderView.Interactive);self.table.horizontalHeader().setStretchLastSection(False)
        for i,width in enumerate((152,157,174,88,41,38,55,53,80,103,65)):self.table.setColumnWidth(i,width)
        self.card=QLabel();self.card.setWordWrap(True);cv.addWidget(self.card)
        self.facts=add_table([ui('Показатель'),ui('Значение'),ui('Единицы'),ui('Числитель'),ui('Знаменатель'),ui('Состояние / причина')],selection=False);cv.addWidget(self.facts,2)
        self.objects=add_table(['ID',ui('Объём, мкм³'),ui('Занятые Z'),'C',ui('Ближайший ID'),ui('Расстояние, мкм')],selection=False);self.objects.setObjectName('aqObjectTable');cv.addWidget(self.objects,1)
        viewrow=QHBoxLayout();self.inspect=QPushButton(ui('Открыть RAW и маски сцены…'));self.inspect.setObjectName('aqInspect');self.inspect_object=QPushButton(ui('Перейти к ID'));self.inspect_object.setObjectName('aqInspectID');self.inspect_neighbor=QPushButton(ui('К соседнему фрагменту'));viewrow.addWidget(self.inspect);viewrow.addWidget(self.inspect_object);viewrow.addWidget(self.inspect_neighbor);cv.addLayout(viewrow)
        self.view_note=QLabel();self.view_note.setWordWrap(True);cv.addWidget(self.view_note)
        controls=QFormLayout();self.exclusion_reason=QComboBox();self.exclusion_reason.setObjectName('aqReason');self.exclusion_reason.addItem(ui('Выберите причину исключения'),None)
        for k in R.EXCLUDE_REASONS:self.exclusion_reason.addItem(REASONS[k],k)
        self.comment=QLineEdit();self.comment.setObjectName('aqComment');self.geometry=QCheckBox(ui('Запросить исключение из геометрии MARIA'));self.geometry.setObjectName('aqGeometry');self.geometry_reason=QLineEdit();self.geometry_reason.setObjectName('aqGeometryReason');self.geometry_reason.setPlaceholderText(ui('Обоснование геометрии при техническом дефекте'))
        controls.addRow(ui('Причина'),self.exclusion_reason);controls.addRow(ui('Комментарий'),self.comment);controls.addRow(self.geometry);controls.addRow(self.geometry_reason);v.addLayout(controls)
        decisions=QHBoxLayout();self.keep=QPushButton(ui('Оставить сцену'));self.keep.setObjectName('aqKeep');self.exclude=QPushButton(ui('Исключить целую сцену'));self.exclude.setObjectName('aqExclude');self.review=QPushButton(ui('На рассмотрении'));self.review.setObjectName('aqReview')
        for b,decision in ((self.keep,'INCLUDE'),(self.exclude,'EXCLUDE'),(self.review,'REVIEW')):decisions.addWidget(b);b.clicked.connect(lambda checked=False,d=decision:self.safe(lambda:self.decide(d)))
        v.addLayout(decisions)
        self.filter.currentIndexChanged.connect(self.filter_changed);self.table.currentCellChanged.connect(self.scene_changed);self.table.itemSelectionChanged.connect(self.update_actions)
        self.next.clicked.connect(self.next_pending);self.manual.clicked.connect(lambda:self.safe(self.add_manual));self.inspect.clicked.connect(lambda:self.safe(self.open_view));self.inspect_object.clicked.connect(lambda:self.safe(lambda:self.open_view(self.object_id())));self.inspect_neighbor.clicked.connect(lambda:self.safe(lambda:self.open_view(self.object_id(neighbor=True))))
        self.objects.cellDoubleClicked.connect(lambda *_:self.safe(lambda:self.open_view(self.object_id())));self.objects.currentCellChanged.connect(self.update_actions);self.author.textChanged.connect(self.update_actions)

    def _confirm_tab(self):
        pane=QWidget();scroll=QScrollArea();scroll.setWidgetResizable(True);scroll.setWidget(pane);self.tabs.addTab(scroll,ui('3 · Состав и подтверждение'));v=QVBoxLayout(pane)
        self.summary_note=QLabel();self.summary_note.setWordWrap(True);v.addWidget(self.summary_note)
        self.totals=add_table([ui('Канал'),ui('Исходный N'),ui('Исходный V, мкм³'),ui('Исходная плотность, мм⁻³'),ui('Охват B'),ui('Выбранный N'),ui('Выбранный V, мкм³'),ui('Выбранная плотность, мм⁻³'),ui('Охват выбранного')],selection=False);self.totals.setMinimumHeight(122);self.totals.setMaximumHeight(135);v.addWidget(self.totals)
        self.charts=ReviewCharts();v.addWidget(self.charts)
        self.section_table=add_table([ui('Срез'),ui('Сторона'),ui('Всего полей'),ui('Исходный состав'),ui('Выбранный состав'),ui('Состояние')],selection=False);self.section_table.setMinimumHeight(105);self.section_table.setMaximumHeight(150);v.addWidget(self.section_table)
        self.confirm_notice=QLabel();self.confirm_notice.setWordWrap(True);v.insertWidget(2,self.confirm_notice)
        self.legend=QLabel(ui('Зелёный — сохранённые сцены, оранжевый — исключения, серый — нерешённые. Плотность = 10⁹ × сумма CORE-якорей / сумма наблюдаемого CORE, мкм³. Отсутствующие данные не равны нулю.'));self.legend.setWordWrap(True);v.insertWidget(3,self.legend);v.addStretch()

    def safe(self,fn):
        try:return fn()
        except Exception as e:self.failed(e)
    def failed(self,error):self.status.setText(diagnostic(error));self.status.setStyleSheet('color:#a33227')
    def message(self,text):self.status.setText(text);self.status.setStyleSheet('color:#275b54')
    def start_task(self,fn,done,*,failure=None,seconds=None):
        if self.task is not None:return
        cancel=Event();self.cancel_event=cancel;start=time.monotonic();self.progress.setRange(0,0);self.progress.setVisible(True);self.message(ui('Проверяются сохранённые данные…'))
        def boundary():
            if cancel.is_set():raise Cancelled()
            if seconds is not None and time.monotonic()-start>=seconds:raise RouteError('AQ02_BUDGET','Истёк лимит диагностики; завершённые поля сохранены.')
        task=Task(lambda:fn(boundary),self);self.task=task;state={}
        task.done.connect(lambda result:state.update(result=result));task.failed.connect(lambda error:state.update(error=error))
        def finish():
            self.task=None;self.cancel_event=None;self.progress.setVisible(False);task.deleteLater()
            if 'error' in state:
                error=state['error']
                if isinstance(error,Cancelled):self.message(ui('Подготовка приостановлена; завершённые доказательства сохранены.'))
                else:
                    self.close_pending=False
                    if failure:failure(error)
                    else:self.failed(error)
            elif 'result' in state:self.safe(lambda:done(state['result']))
            self.update_actions()
            if self.close_pending and self.task is None:QTimer.singleShot(0,self.close)
        task.finished.connect(finish);self.update_actions();task.start()
    def cancel_task(self):
        if self.cancel_event:self.cancel_event.set();self.message(ui('Ожидается безопасная точка…'))
    def on_progress(self,v):
        if 'total' in v:self.progress.setRange(0,max(1,v['total']));self.progress.setValue(v.get('completed',0))
        self.message(join_text(' · ', ({'FEATURES':ui('Диагностика сцен'),'RANK':ui('Ранжирование'),'ACCOUNTING':ui('Поканальная сводка'),'COMPLETE':ui('Готово')}.get(v.get('stage'),str(v.get('stage',''))),str(v.get('scene_id','')),str(v.get('completed',''))+'/'+str(v.get('total','')))))

    def catalog_ready(self,cat):
        self.catalog=cat;self.restoring=True
        try:
            self.generation.clear()
            for gen in sorted({r['generation_id'] for r in cat['options']}):self.generation.addItem(gen,gen)
            self.baseline.clear()
            for b in cat['baselines']:
                name=ui('Полный исходный состав') if b['kind']=='ALL_EXPECTED' else ui('Подтверждённый технический состав')
                self.baseline.addItem(name+' · '+str(b['included'])+'/'+str(b['expected'])+' · '+b['id'][:10],b['id'])
            idx=self.baseline.findData(self.preferred_cohort)
            if idx>=0:self.baseline.setCurrentIndex(idx)
            self.populate_drafts()
        finally:self.restoring=False
        self.options_changed();self.message(ui('Выберите выпуск, канал и исходный состав.'));self.update_actions()
    def populate_drafts(self):
        self.drafts.clear()
        for d in self.catalog.get('drafts',[]):
            self.drafts.addItem(CHANNELS[d['target']]+' · '+reason(d['state'])+' · '+d['updated_at'][:16]+' · '+d['draft_id'][:10],d['draft_id'])
    def option(self):
        return next((r for r in (self.catalog or {}).get('options',[]) if r['id']==self.variant.currentData()),None)
    def options_changed(self,*_):
        if self.restoring or self.catalog is None:return
        self.restoring=True
        try:
            self.variant.clear()
            for r in self.catalog['options']:
                if r['generation_id']==self.generation.currentData() and r['target']==self.channel.currentData():self.variant.addItem(str(r['variant'] or 'UNAVAILABLE')+' · '+str(r['ready'])+'/'+str(r['expected']),r['id'])
        finally:self.restoring=False
        self.variant_changed()
    def variant_changed(self,*_):
        if self.restoring or self.catalog is None:return
        o=self.option();self.restoring=True
        try:
            self.frozen_profile=None;self.train=None;self.set_train(None,changed=False)
            for k,x in self.fields.items():x.setValue(DEFAULTS[k])
            self.grouping.setCurrentIndex(0);self.z_ack.setChecked(False)
            self.profiles.clear();self.profiles.addItem(ui('Новый исследовательский профиль'),None)
            if o:
                for p in self.catalog['profiles']:
                    if p['target']==o['target'] and p['route']==o['route'] and p['applicable_grid']['z_step_um']==o['z_step_um']:self.profiles.addItem(p['id'][:12]+' · '+p['basis'],p['id'])
                self.z_ack.setVisible(o['z_step_um']!=2.5)
                self.show_option(o)
        finally:self.restoring=False
        self.form_changed()
    def show_option(self,o):
        self.source_info.setText(ui('Проект {0} · {1}. Поля: {2}/{3}; native RAW привязан {4}, локально {5}; Z = {6} мкм. Оценка RAM {7} МиБ, диск {8} МиБ.',o['project_id'],o['route'] or '—',o['ready'],o['expected'],o['native_registered'],o['native_local'],num(o['z_step_um']),num(o['estimated_peak_RAM_bytes']/2**20),num(o['estimated_diagnostic_disk_bytes']/2**20))+'\n'+join_text(' · ',o['acquisition_groups'])+(ui('\nНесовместимые модели, маршруты или шаги Z: выберите другой выпуск.') if not o['compatible'] else ''))
    def form_changed(self,*_):
        if self.restoring:return
        self.frozen_profile=None;self.profile_info.setText(ui('Пороги не закреплены. Предпросмотр не разрешает исключения.'));self.update_actions()
    def current_profile(self):
        o=self.option()
        if not o or not o['compatible']:raise RouteError('AQ02_SOURCE',ui('Выберите совместимый выпуск масок.'))
        if o['z_step_um']!=2.5 and not self.z_ack.isChecked():raise RouteError('AQ02_Z',ui('Подтвердите полный набор порогов для выбранного Z-шага.'))
        if self.frozen_profile:return self.frozen_profile
        return make_profile(o['target'],z_step_um=o['z_step_um'],route=o['route'],grouping=self.grouping.currentData(),values={k:x.value() for k,x in self.fields.items()},train_witness=self.train)
    def set_train(self,witness,*,changed=True):
        self.train=witness
        if witness:
            vol=witness['volume_um3'];c=witness['contrast'];self.train_info.setText(ui('TRAIN: {0} полных из {1} ID; Q10/медиана/Q90 = {2} / {3} / {4} мкм³; C {5}/{6}; занятые Z: {7}.',witness['N_complete'],witness['N_ids'],num(vol['Q10']),num(vol['median']),num(vol['Q90']),c['K'],c['complete'],str(witness['occupied_planes_histogram'])))
        else:self.train_info.setText(ui('TRAIN-основание не приложено.'))
        if changed:self.form_changed()
        self.update_actions()
    def choose_train(self):
        o=self.option();paths,_=QFileDialog.getOpenFileNames(self,ui('Закреплённые TRAIN объёмные GT'),'',ui('Манифесты JSON (*.json)'))
        if paths:self.start_task(lambda boundary:R.train_profile_evidence(self.root,o,paths,boundary=boundary),self.set_train)
    def use_train(self):
        if self.train and self.train['suggested_V_min_um3'] is not None:self.fields['V_min_um3'].setValue(self.train['suggested_V_min_um3'])
    def load_profile(self):
        p=next((p for p in self.catalog['profiles'] if p['id']==self.profiles.currentData()),None)
        if p:self.apply_profile(p)
    def apply_profile(self,p):
        self.restoring=True
        try:
            for k,v in p['thresholds'].items():self.fields[k].setValue(v)
            self.grouping.setCurrentIndex(self.grouping.findData(p['grouping']));self.z_ack.setChecked(True);self.set_train(p['train_witness'],changed=False);self.frozen_profile=p
            self.profile_info.setText(ui('Закреплённый профиль · ')+p['id'][:16]+' · '+p['basis']+' · PROVISIONAL')
        finally:self.restoring=False
        self.update_actions()
    def freeze_profile(self):
        p=self.current_profile()
        def done(saved):
            if all(v['id']!=saved['id'] for v in self.catalog['profiles']):self.catalog['profiles'].append(saved);self.profiles.addItem(saved['id'][:12]+' · '+saved['basis'],saved['id'])
            self.profiles.setCurrentIndex(self.profiles.findData(saved['id']));self.apply_profile(saved);self.message(ui('Профиль сохранён; подготовьте очередь.'))
        self.start_task(lambda boundary:R.save_profile(self.root,p),done)
    def replacing(self):
        return not self.dirty or QMessageBox.question(self,ui('Несохранённый черновик'),ui('Продолжить без сохранения последних изменений?'),QMessageBox.Yes|QMessageBox.No,QMessageBox.No)==QMessageBox.Yes
    def prepare_queue(self,preview,parent=None):
        if not self.replacing():return
        p=self.current_profile();o=self.option();cohort=self.baseline.currentData()
        if not preview and self.frozen_profile is None:raise RouteError('AQ02_PROFILE',ui('Сначала сохраните профиль для этой очереди.'))
        if not cohort:raise RouteError('AQ02_BASELINE',ui('Выберите закреплённый исходный состав.'))
        self.start_task(lambda boundary:R.prepare_review(self.root,p,generation_id=o['generation_id'],variant=o['variant'],cohort_id=cohort,parent_selection_id=parent,preview=preview,boundary=boundary,progress=lambda **v:self.progressPosted.emit(v)),self.load_bundle,seconds=o['wall_seconds'])
    def restore_draft(self):
        if not self.replacing():return
        d=next((r for r in self.catalog['drafts'] if r['draft_id']==self.drafts.currentData()),None)
        if not d:return
        def load(boundary):
            try:return R.open_draft(self.root,d['target'],d['profile_id'],d['draft_id'],fresh=True,boundary=boundary)
            except Cancelled:raise
            except (RouteError,OSError) as e:
                value=R.open_draft(self.root,d['target'],d['profile_id'],d['draft_id'],fresh=False,boundary=boundary);value['stale_reason']=str(e);return value
        self.start_task(load,self.load_bundle)
    def clone_selection(self):
        if not self.bundle or not self.bundle.get('selection') or not self.current_fresh:return
        self.prepare_queue(False,self.bundle['selection']['id'])
    def remember_draft(self,d):
        if not d:return
        row={k:d[k] for k in ('draft_id','id','target','profile_id','queue_id','generation_id','state','updated_at','baseline_id','selection_id')}
        self.catalog['drafts']=[row]+[r for r in self.catalog['drafts'] if r['draft_id']!=row['draft_id']];self.populate_drafts();self.drafts.setCurrentIndex(self.drafts.findData(row['draft_id']))
    def load_bundle(self,b):
        self.bundle=b;d=b.get('draft');q=b['queue'];self.current_fresh=bool(b.get('fresh'));self.dirty=False;self.evidence=None;self.evidence_cache={};self.shown=[]
        self.rows={r['scene_id']:deepcopy(r) for r in (d['rows'] if d else R.initial_rows(q))};self.nav=deepcopy(d['navigation'] if d else R._nav(None,q));self.remember_draft(d)
        # Restore exact source and profile controls without touching decisions.
        self.restoring=True
        try:
            self.generation.setCurrentIndex(self.generation.findData(q['generation_id']));self.channel.setCurrentIndex(self.channel.findData(q['target']))
            self.variant.clear()
            option_ids={r['unit_key'] for r in b['scope']['roster'] if r['unit_key']}
            for o in self.catalog['options']:
                if o['generation_id']==q['generation_id'] and o['target']==q['target']:
                    self.variant.addItem(str(o['variant'] or 'UNAVAILABLE')+' · '+str(o['ready'])+'/'+str(o['expected']),o['id'])
            # Match a saved option by its immutable unit keys, not its visual index.
            matched=next((o for o in self.catalog['options'] if o['target']==q['target'] and o['generation_id']==q['generation_id'] and set(o['unit_keys'])==option_ids),None)
            if matched:self.variant.setCurrentIndex(self.variant.findData(matched['id']));self.show_option(matched)
            self.profiles.clear();self.profiles.addItem(ui('Новый исследовательский профиль'),None)
            for p in self.catalog['profiles']:
                if p['target']==q['target'] and p['route']==b['profile']['route'] and p['applicable_grid']==b['profile']['applicable_grid']:self.profiles.addItem(p['id'][:12]+' · '+p['basis'],p['id'])
            self.profiles.setCurrentIndex(max(0,self.profiles.findData(b['profile']['id'])))
            self.z_ack.setVisible(b['profile']['applicable_grid']['z_step_um']!=2.5)
            base=d['baseline'] if d else b['baseline'];idx=self.baseline.findData(base['cohort_id'])
            if idx>=0:self.baseline.setCurrentIndex(idx)
            self.filter.setCurrentIndex(self.filter.findData(self.nav['filter']))
        finally:self.restoring=False
        self.apply_profile(b['profile'])
        if d is None:self.frozen_profile=None;self.profile_info.setText(ui('Пороги не закреплены. Предпросмотр не разрешает исключения.'))
        if d and not self.author.text().strip():
            seen=sorted(((r.get('decided_at') or (r.get('view') or {}).get('viewed_at') or '',r.get('author') or (r.get('view') or {}).get('actor')) for r in d['rows']),reverse=True)
            if seen and seen[0][1]:self.author.setText(seen[0][1])
        self.tabs.setCurrentIndex(2 if b.get('selection') else 1);self.render_table();self.update_summary()
        if b.get('stale_reason'):self.message(ui('Историческая редакция, только чтение: ')+b['stale_reason'])
        elif b.get('selection'):self.message(ui('Подтверждённая анатомическая редакция сохранена.'))
        elif d:self.message(ui('Черновик открыт; просмотрите все обязательные поля.'))
        else:self.message(ui('Предпросмотр: решения не сохраняются до закрепления профиля и черновика.'))
        self.update_actions()

    def editable(self):return bool(self.bundle and self.bundle.get('draft') and self.bundle['draft']['state']=='DRAFT' and self.current_fresh)
    def fact(self,scene):return next(r for r in self.bundle['queue']['rows'] if r['scene_id']==scene)
    def pending(self,s):
        r=self.rows[s];return self.fact(s)['blocked'] or r['decision']=='REVIEW' or (self.fact(s)['required'] or r['manual']) and r['view'] is None
    def filter_changed(self,*_):
        if self.nav and not self.restoring:self.nav['filter']=self.filter.currentData();self.dirty=self.dirty or self.editable();self.render_table();self.update_actions()
    def visible_fact(self,r):
        d=self.rows[r['scene_id']];f=self.filter.currentData()
        return f=='ALL' or f=='QUEUE' and (r['candidate'] or r['blocked'] or d['manual'] or d['decision']=='EXCLUDE') or f in r['reasons'] or f=='MULTIPLE' and len(r['reasons'])>1 or f=='MANUAL' and d['manual'] or f=='BLOCKED' and r['blocked'] or f=='UNRESOLVED' and self.pending(r['scene_id']) or f=='EXCLUDED' and d['decision']=='EXCLUDE'
    def render_table(self):
        if not self.bundle:return
        q=self.bundle['queue'];selected=self.nav['scene_id'];self.shown=[r for r in q['rows'] if self.visible_fact(r)]
        meta={r['scene_id']:r for r in self.bundle['accounting']['rows'] if r['target']==q['target']};lines=[]
        for r in self.shown:
            scene=r['scene_id'];m=r['features'];d=self.rows[scene];s=meta[scene];source=r.get('source') or {};selector=source.get('selectors',{});features=lambda k:m[k]['value']
            why=join_text(' · ',(reason(x) for x in r['reasons'])) or (reason(r['reason']) if r['blocked'] else ui('Ручная отметка') if d['manual'] else '—')
            baseline=(self.bundle.get('draft') or {'baseline':self.bundle['baseline']})['baseline']
            decision=(ui('Исходно исключена')+' · ' if scene in baseline['excluded_scenes'] else '')+reason((d['reason'] or d['decision']) if d['decision']=='INCLUDE' else d['decision'])
            lines.append([scene+((' · S '+str(selector['S'])) if 'S' in selector else ''),decision,why,(s['section'] or '—')+' / '+(s['side'] or '—'),num(features('N_anchor')),num(features('G')),percent(features('U')),percent(r['rank']['value']),percent(features('S'))+' / '+percent(features('F')),num(features('C_median'))+' / '+percent(features('L')),percent(features('coverage_complete'))])
        with QSignalBlocker(self.table):
            fill(self.table,lines)
            for i,r in enumerate(self.shown):
                self.table.item(i,0).setToolTip(r['scene_id']+' · '+str(meta[r['scene_id']].get('source_name') or '—'))
                self.table.item(i,1).setToolTip(display(reason(self.rows[r['scene_id']]['reason'] or self.rows[r['scene_id']]['decision'])))
                self.table.item(i,2).setToolTip(self.table.item(i,2).text())
            idx=next((i for i,r in enumerate(self.shown) if r['scene_id']==selected),0)
            if self.shown:self.table.setCurrentCell(idx,0)
        self.scene_changed()
    def selected_scene(self):
        i=self.table.currentRow();return self.shown[i]['scene_id'] if hasattr(self,'shown') and 0<=i<len(self.shown) else None
    def scene_changed(self,*_):
        if not self.bundle or self.restoring:return
        scene=self.selected_scene();self.evidence=None;self.objects.setRowCount(0);self.facts.setRowCount(0)
        if not scene:self.card.setText(ui('В этом фильтре нет сцен.'));self.view_note.clear();self.update_actions();return
        if self.nav['scene_id']!=scene:self.nav.update(scene_id=scene,source_z=None,label_id=None,x=None,y=None);self.dirty=self.dirty or self.editable()
        r=self.fact(scene);d=self.rows[scene];q=self.bundle['queue'];meta=next(x for x in self.bundle['accounting']['rows'] if x['scene_id']==scene and x['target']==q['target']);group=next((g for g in q['groups'] if g['id']==r['group_id']),None)
        group_info=(group['id'][:12]+' · '+ui('{0} сопоставимых сцен',group['valid_count'])+' · '+reason(group['reason'] or group['state'])) if group else reason(r['group_reason'])
        self.card.setText(scene+' · '+CHANNELS[q['target']]+' · '+reason(r['state'])+'\n'+str(meta.get('source_name') or '—')+' · '+ui('Группа сравнения: ')+group_info+'\n'+join_text(' · ',(reason(x) for x in r['reasons'])))
        records={**r['features'],'rank':r['rank']};fill(self.facts,[[FEATURE_LABELS.get(k,k),num(v['value']),v.get('unit','1'),num(v.get('numerator')),num(v.get('denominator')),reason(v.get('reason') or v['state'])] for k,v in sorted(records.items(),key=lambda item: list(FEATURE_LABELS).index(item[0]) if item[0] in FEATURE_LABELS else len(FEATURE_LABELS))])
        view=d['view'];self.view_note.setText(ui('Индивидуальный просмотр: ')+(view['viewed_at']+' · '+view['raw_display_state'] if view else ui('ещё не подтверждён')))
        self.exclusion_reason.setCurrentIndex(max(0,self.exclusion_reason.findData(d['reason'])));self.comment.setText(d['comment']);self.geometry.setChecked(d['request_geometry_exclusion']);self.geometry_reason.setText(d['geometry_reason'])
        if not r['blocked'] and r['evidence_id'] in self.evidence_cache:self.show_evidence(self.evidence_cache[r['evidence_id']])
        elif self.task is None and not r['blocked']:
            b=self.bundle
            def done(e):
                if self.bundle is b and self.selected_scene()==scene:
                    if len(self.evidence_cache)>=8:self.evidence_cache.pop(next(iter(self.evidence_cache)))
                    self.evidence_cache[e['id']]=e;self.show_evidence(e)
            self.start_task(lambda boundary:scene_record(self.root,b['queue'],b['scope'],b['profile'],scene,fresh=False),done)
        self.update_actions()
    def show_evidence(self,e):
        self.evidence=e;by={r['id']:r for r in e['objects']};self.object_rows=e['object_diagnostics']
        fill(self.objects,[[str(r['id']),num(r['volume_um3']),r['occupied_planes'],num(by[r['id']]['photometry']['C']),num(r['nearest_small_id']),num(r['nearest_small_distance_um'])] for r in self.object_rows]);self.message(ui('Доказательства выбранной сцены доступны.'));self.update_actions()
    def object_id(self,neighbor=False):
        i=self.objects.currentRow()
        if i<0 or not self.evidence or i>=len(self.object_rows):raise RouteError('AQ02_VIEW',ui('Выберите исходный ID объекта.'))
        value=self.object_rows[i]['nearest_small_id' if neighbor else 'id']
        if value is None:raise RouteError('AQ02_VIEW',ui('Для этого объекта нет зарегистрированного соседнего фрагмента.'))
        return value
    def next_pending(self):
        if not self.bundle:return
        values=[r['scene_id'] for r in self.bundle['queue']['rows'] if self.pending(r['scene_id']) and not r['blocked']]
        if not values:self.message(ui('Все доступные обязательные сцены решены.'));return
        s=self.selected_scene();idx=(values.index(s)+1)%len(values) if s in values else 0;self.nav['scene_id']=values[idx];self.nav.update(source_z=None,label_id=None,x=None,y=None);self.nav['filter']='UNRESOLVED';self.dirty=self.dirty or self.editable()
        with QSignalBlocker(self.filter):self.filter.setCurrentIndex(self.filter.findData('UNRESOLVED'))
        self.render_table()
    def add_manual(self):
        s=self.selected_scene()
        if s and self.editable():self.rows[s]=R.edit_decision(self.rows[s],'REVIEW',actor=self.author.text());self.dirty=True;self.render_table();self.update_summary()
    def open_view(self,label_id=None):
        s=self.selected_scene()
        if not s or self.fact(s)['blocked']:return
        b=self.bundle;q=b['queue'];nav=deepcopy(self.nav)
        if label_id is not None:nav.update(source_z=None,x=None,y=None,label_id=label_id)
        else:label_id=nav.get('label_id')
        def done(data):
            from .analysis_viewer import AnalysisInspector
            if self.bundle is not b or self.selected_scene()!=s:return
            e=data['anatomical_evidence']
            view=AnalysisInspector(data,self,anatomical_review=True,navigation=nav);self.viewer=view;view.setAttribute(Qt.WA_DeleteOnClose);view.setWindowModality(Qt.WindowModal)
            if not self.editable():view.attest_button.hide()
            def attested(mark):
                try:
                    self.rows[s]['view']=R.attest_view(q,e,data['anatomical_inspection'],actor=self.author.text(),source_z=mark['source_z'],label_id=mark['label_id'],raw_display_state=mark['raw_display_state'])
                    # Refreshing an attestation requires a new decision; do not
                    # reuse a timestamp older than the newly viewed evidence.
                    if self.rows[s]['decision'] in ('INCLUDE','EXCLUDE'):
                        self.rows[s]=R.edit_decision(self.rows[s],'REVIEW',actor=self.author.text())
                    self.dirty=True;self.view_note.setText(ui('Просмотр отдельной сцены подтверждён. Теперь выберите решение.'));self.update_actions()
                except Exception as error:self.failed(error)
            view.reviewAttested.connect(attested)
            def closed():
                if self.viewer is view:
                    self.nav.update(scene_id=s,source_z=view.z.value(),x=view.x.value(),y=view.y.value(),label_id=view.selected if any(r['id']==view.selected for r in view.rows) else None)
                    self.dirty=self.dirty or self.editable();self.viewer=None;self.update_actions()
                    if self.close_pending:QTimer.singleShot(0,self.close)
            view.finished.connect(lambda *_:closed());view.show();self.update_actions()
        self.start_task(lambda boundary:inspection(self.root,q['id'],s,label_id=label_id,boundary=boundary,historical=not self.current_fresh),done)
    def selected_scenes(self):
        ids=sorted({i.row() for i in self.table.selectedIndexes()});return [self.shown[i]['scene_id'] for i in ids] if ids else ([self.selected_scene()] if self.selected_scene() else [])
    def decide(self,decision):
        if not self.editable():return
        selected=self.selected_scenes();actor=self.author.text().strip();why=self.exclusion_reason.currentData();comment=self.comment.text();geo=self.geometry.isChecked();why_geo=self.geometry_reason.text()
        if not selected:return
        if any(self.fact(s)['blocked'] for s in selected):raise RouteError('AQ02_BLOCKED',ui('Восстановите повреждённые или отсутствующие входы перед подтверждением.'))
        if len(selected)>1:
            if any(not self.rows[s]['view'] or self.rows[s]['view']['actor']!=actor for s in selected):raise RouteError('AQ02_VIEW',ui('Групповое решение доступно только для индивидуально просмотренных полей.'))
            text=reason(decision)+' · '+reason(why)+'\n'+'\n'.join(selected)+(('\n'+comment) if comment else '')
            if QMessageBox.question(self,ui('Подтвердить групповое решение'),text,QMessageBox.Yes|QMessageBox.No,QMessageBox.No)!=QMessageBox.Yes:return
        changes={}
        for s in selected:
            r=self.rows[s]
            if decision!='REVIEW' and (not r['view'] or r['view']['actor']!=actor):raise RouteError('AQ02_VIEW',ui('Сначала просмотрите отдельную сцену под указанным автором.'))
            changes[s]=R.edit_decision(r,decision,actor=actor,reason=why,comment=comment,request_geometry_exclusion=geo,geometry_reason=why_geo if geo else '')
        self.rows.update(changes);self.dirty=True;self.render_table();self.update_summary();self.update_actions()
    def update_summary(self):
        if not self.bundle:return
        b=self.bundle;d=b.get('draft');base=d['baseline'] if d else b['baseline'];q=b['queue'];s=R.preview_summary(q,base,b['accounting'],list(self.rows.values()));self.summary=s
        self.summary_note.setText(ui('Исходный состав: {0}; кандидаты: {1}; выбранный состав: {2}; новых исключений: {3}; нерешённых: {4}; ошибок входа: {5}.',len(s['baseline_included_scenes']),s['candidate_scenes'],len(s['effective_included_scenes']),len(s['anatomical_excluded_scenes']),s['unresolved_scenes'],s['blocked_scenes']))
        def side(x):return [num(x['N']),num(x['V_um3']),num(x['rho_per_mm3']),str(x['measured'])+'/'+str(x['expected'])+' · '+reason(x['state'])]
        fill(self.totals,[[CHANNELS[r['target']],*side(r['baseline']),*side(r['anatomical_selected'])] for r in s['channels']]);fill(self.section_table,[[r['section'] or ui('Неизвестно'),r['side'] or '—',r['expected'],r['baseline'],r['selected'],ui('Весь срез исключён') if r['fully_excluded'] else ui('Группировка неизвестна') if not r['grouping_known'] else '—'] for r in s['sections']]);self.charts.set_data(q,s,list(self.rows.values()))
        self.confirm_notice.setText(ui('Решения применяются ко всем каналам. Геометрия MARIA только по явному запросу; анатомический допуск отсутствует.')+'\n'+(ui('Исходный отчёт ещё не сформирован; его можно подготовить в диалоге передачи из принятых измерений.') if base['report']['state']!='COMMITTED' else ui('Исходный отчёт закреплён: ')+base['report']['report_id'][:12])+(('\n'+ui('Редакция: ')+b['selection']['id'][:16]) if b.get('selection') else ''))
    def write(self,confirm):
        if not self.editable():return
        actor=self.author.text().strip();b=self.bundle;d=b['draft'];rows=sorted(deepcopy(list(self.rows.values())),key=lambda r:r['scene_id']);nav=deepcopy(self.nav);empty=not self.summary['effective_included_scenes']
        if confirm:
            if not actor:raise RouteError('AQ02_DECISION',ui('Укажите автора подтверждения.'))
            if any(self.pending(s) for s in self.rows):raise RouteError('AQ02_PENDING',ui('Решите все обязательные и вручную добавленные сцены.'))
            if empty and QMessageBox.question(self,ui('Полностью пустая выборка'),ui('Все поля исключены. Подтвердить пустой состав? Объём MARIA в этом случае не создаётся.'),QMessageBox.Yes|QMessageBox.No,QMessageBox.No)!=QMessageBox.Yes:return
            if QMessageBox.question(self,ui('Подтвердить редакцию'),ui('Закрепить отдельную выборку для всех каналов? Старый технический QC и отчёт останутся неизменными.'),QMessageBox.Yes|QMessageBox.No,QMessageBox.No)!=QMessageBox.Yes:return
        def saved(value):
            self.bundle=value;self.rows={r['scene_id']:deepcopy(r) for r in value['draft']['rows']};self.dirty=False;self.remember_draft(value['draft']);self.update_summary();self.message(ui('Редакция подтверждена и сохранена.') if confirm else ui('Черновик сохранён.'))
            if confirm:self.tabs.setCurrentIndex(2)
            self.update_actions()
        self.start_task(lambda boundary:R.save_draft(self.root,d,rows,nav,actor=actor,confirm=confirm,empty_confirmed=empty if confirm else False,boundary=boundary),saved)
    def update_actions(self,*_):
        if self.restoring:return
        busy=self.task is not None or self.viewer is not None;self.tabs.setEnabled(not busy);self.stop.setEnabled(self.task is not None);o=self.option();ready=bool(not busy and o and o['compatible'] and self.baseline.currentData());verified=bool(ready and (o['z_step_um']==2.5 or self.z_ack.isChecked()))
        self.freeze.setEnabled(verified);self.preview.setEnabled(verified);self.prepare.setEnabled(verified and self.frozen_profile is not None);self.train_btn.setEnabled(ready);self.train_use.setEnabled(not busy and self.train is not None and self.train.get('suggested_V_min_um3') is not None);self.open_saved.setEnabled(not busy and self.drafts.currentData() is not None);self.new_from.setEnabled(not busy and bool(self.bundle and self.bundle.get('selection') and self.current_fresh));self.transfer.setEnabled(not busy and bool(self.bundle and self.bundle.get('selection') and self.current_fresh))
        s=self.selected_scene();edit=self.editable() and not busy;actor=bool(self.author.text().strip());has=bool(s and self.bundle and not self.fact(s)['blocked']);view=bool(has and self.rows[s]['view'] and self.rows[s]['view']['actor']==self.author.text().strip());self.inspect.setEnabled(not busy and has and (not edit or actor));self.inspect_object.setEnabled(self.inspect.isEnabled() and self.evidence is not None and self.objects.currentRow()>=0);self.inspect_neighbor.setEnabled(self.inspect_object.isEnabled() and self.object_rows[self.objects.currentRow()]['nearest_small_id'] is not None);self.next.setEnabled(bool(self.bundle) and not busy);self.manual.setEnabled(edit and has and actor);self.keep.setEnabled(edit and view);self.exclude.setEnabled(edit and view);self.review.setEnabled(edit and has and actor);self.save.setEnabled(edit);self.approve.setEnabled(edit and actor and not any(self.pending(s) for s in self.rows))
    def open_transfer(self):
        if not self.bundle or not self.bundle.get('selection') or not self.current_fresh or self.task is not None:return
        from .analysis_maria_transfer_ui import MariaTransferDialog
        dialog=MariaTransferDialog(self,root=self.root,selection_id=self.bundle['selection']['id'])
        dialog.exec();dialog.deleteLater()

    def closeEvent(self,event):
        if self.viewer is not None:
            self.close_pending=True;self.viewer.close();event.ignore();return
        if self.task is not None:self.close_pending=True;self.cancel_task();event.ignore();return
        if self.dirty and self.editable():
            answer=QMessageBox.question(self,ui('Несохранённый черновик'),ui('Сохранить последние решения и позицию просмотра перед закрытием?'),QMessageBox.Save|QMessageBox.Discard|QMessageBox.Cancel,QMessageBox.Save)
            if answer==QMessageBox.Cancel:self.close_pending=False;event.ignore();return
            if answer==QMessageBox.Save:self.close_pending=True;self.safe(lambda:self.write(False));event.ignore();return
        self.close_pending=False;event.accept();super().reject()
    def reject(self):self.close()
