"""Operator-facing profile selection. JSON is selected/registered, never edited."""

from .ui_text import ui, join_text, diagnostic
from .ui_numbers import decimal_text, parse_decimal_list
import copy
from pathlib import Path
from PySide6.QtCore import Qt,Signal,QSignalBlocker
from PySide6.QtWidgets import QVBoxLayout, QHBoxLayout, QDialogButtonBox, QScrollArea
from .qt_text import QDialog, QLabel, QFormLayout, QPushButton, QComboBox, QLineEdit, QCheckBox, QDoubleSpinBox, QWidget
from .analysis_contracts import *
from .analysis_domains import register_tissue,register_tissue_map
from .analysis_scene_triage import DIRECT,FEATURES
from .route_layout import compact_combo,fit_available,guard_form_wheels

FLAG_LABELS = {
    'QC_FAIL': 'P16 FAIL', 'PRIORITY_INPUT_ERROR': ui('Ошибка входа'),
    'VALID_EMPTY_MASK': ui('Пустая CORE-маска'), 'ZERO_CORE_ANCHORS': ui('0 якорей'),
    'LOW_OBJECT_SUPPORT': ui('1–4 якоря'), 'MANUAL_REVIEW': ui('Отмечена вручную'),
    'EVIDENCE_CHANGED': ui('Доказательства изменились'), 'LOW_AF488_DENSITY_TAIL': ui('Низкая плотность'),
    'LOW_RAW_CONTRAST_TAIL': ui('Низкий контраст объектов'), 'NARROW_RAW_RANGE_TAIL': ui('Узкий диапазон RAW'),
    'FRAGMENTATION_TAIL': ui('Фрагментация масок'), 'PRIORITY_COUNT_UNKNOWN': ui('Якоря неизвестны'),
    'PRIORITY_CHANNEL_MISSING': ui('Нет AF488'), 'COARSE_AXIAL_SAMPLING': ui('Крупный шаг Z'),
    'LOW_AXIAL_SUPPORT': ui('Мало слоёв Z'), 'OBSERVED_BOUNDARY_OR_INVALID_SUPPORT': ui('Контакт с границей опоры'),
    'CORE_BOUNDARY_CONTACT_NOT_CONTEXT_TRUNCATION': ui('Контакт с границей CORE'),
    'PARTIAL_OBJECT_EVIDENCE': ui('Частичные признаки P16'), 'QC_ANCHOR_ROSTER_INCOMPLETE': ui('Не все якоря привязаны к маскам CORE'),
}
MEASURE_LABELS = {'density': ui('Плотность'), 'contrast': ui('Контраст c < 1'),
                  'raw_range': ui('Диапазон RAW P95 − P10'), 'fragmentation': ui('Крупнейшая 6-компонента < 80%')}
MEASURE_REASONS = {
    'OBJECT_MEASUREMENT_MISSING': ui('нет измеренных объектов'),
    'TOO_FEW_MEASURED_OBJECTS': ui('меньше 5 измеренных объектов'),
    'LOW_COMPLETE_OBJECT_COVERAGE': ui('охват полных объектов ниже 80%'),
    'COMPARISON_GROUP_UNREGISTERED': ui('нет подтверждённой группы сравнения'),
    'COMPARISON_GROUP_TOO_SMALL': ui('меньше 20 сопоставимых сцен'),
    'MULTIPLE_SCENE_VARIANTS': ui('несколько вариантов одной сцены'),
    'NATIVE_RAW_NOT_AVAILABLE': ui('native RAW недоступен'),
    'RAW_CORE_SUPPORT_MISMATCH': ui('опоры RAW и CORE не совпали'),
    'CORE_DENSITY_UNAVAILABLE': ui('неизвестны число якорей или объём CORE'),
}
RETAINED_REASONS = {'QC_NOT_REVIEWED_RETAINED': ui('В составе · не просмотрена'),
                    'QC_VISUALLY_RETAINED': ui('Проверена и оставлена')}


class CohortDialog(QDialog):
    unitRequested=Signal(str)
    objectRequested=Signal(str,object)
    saveRequested=Signal(bool)
    def __init__(self,cohort,parent=None,*,evidence=None,actor=None,review=False):
        from PySide6.QtWidgets import QAbstractItemView, QHeaderView
        from .qt_text import QTableWidget, QTableWidgetItem, QPlainTextEdit
        from datetime import datetime,timezone
        self.timestamp=lambda:datetime.now(timezone.utc).isoformat()
        super().__init__(parent);self.setWindowTitle(ui('QC AF488 · просмотр и решения по сценам'));self.resize(1480,800);self.entries={};self.comments={};self.reviewed={};self.original={r['scene_id']:r for r in cohort['scene_rows']};self.facts={r['scene_id']:r for r in (evidence or [])};self.order=list(self.original)
        self.review_mode=review;self.empty_confirmed=False;self.saving=False
        self.decision_origins={};self.viewed={}
        self.manual_scenes={scene for scene,row in self.original.items() if row.get('manual')}
        choices=[(ui('Оставить') if review else ui('Включить'),'INCLUDE'),(ui('Исключить'),'EXCLUDE'),(ui('На рассмотрении'),'REVIEW')]
        self.input_errors=sum('PRIORITY_INPUT_ERROR' in f.get('flags',[]) for f in self.facts.values())
        self.row_indices={scene:i for i,scene in enumerate(self.order)}
        layout=QVBoxLayout(self)
        label=QLabel(ui('Просмотрите сцены очереди AF488. Исключение с указанной причиной действует во всех каналах. Остальные сцены остаются в составе.'))
        label.setWordWrap(True);layout.addWidget(label)
        author=QHBoxLayout();author.addWidget(QLabel(ui('Автор решений')));self.author=QLineEdit(actor or __import__('getpass').getuser());author.addWidget(self.author,1);layout.addLayout(author)
        self.search=QLineEdit();self.search.setPlaceholderText(ui('Найти CZI, номер сцены, флаг или диагностику'))
        filters=QHBoxLayout();self.scope=QComboBox()
        scopes=[(ui('Очередь просмотра'),'CANDIDATES'),(ui('Требуют решения'),'PENDING'),(ui('Прямое основание'),'DIRECT')]
        scopes.extend((FLAG_LABELS[key],key) for key in (*DIRECT, *(feature[0] for feature in FEATURES.values())))
        scopes.extend(((ui('Ошибки входа'),'BLOCKED'),(ui('P16 неопределён или недоступен'),'UNKNOWN'),
                       (ui('Исключённые'),'EXCLUDED'),(ui('Все сцены'),'ALL')))
        for title,key in scopes:
            self.scope.addItem(title,key)
        filters.addWidget(self.scope);filters.addWidget(self.search,1)
        self.next_button=QPushButton(ui('Следующая нерешённая'));self.next_button.clicked.connect(self.next_pending)
        self.blocked_button=QPushButton(ui('Ошибки входа · {0}', (self.input_errors)))
        self.blocked_button.clicked.connect(lambda:self.set_scope('BLOCKED'))
        filters.addWidget(self.next_button);filters.addWidget(self.blocked_button)
        self.next_button.setVisible(review);self.blocked_button.setVisible(review and bool(self.input_errors))
        layout.addLayout(filters)
        self.preview=QLabel();self.preview.setWordWrap(True);layout.addWidget(self.preview)
        line=QHBoxLayout();self.batch=QComboBox()
        for title,val in choices:self.batch.addItem(title,val)
        self.batch_reason=QLineEdit();self.batch_reason.setPlaceholderText(ui('Причина исключения, например артефакт съёмки'));apply=QPushButton(ui('Применить к выделенным…'));apply.clicked.connect(self.confirm_selected)
        select=QPushButton(ui('Выделить видимые'));select.clicked.connect(lambda:self.table.selectAll())
        for w in (select,self.batch,self.batch_reason,apply):line.addWidget(w,1 if w is self.batch_reason else 0)
        layout.addLayout(line);self.table=QTableWidget(len(self.order),8);self.table.setHorizontalHeaderLabels([ui('Сцена'),ui('Якоря CORE'),'P16',ui('Приоритет просмотра'),ui('Решение'),ui('Причина'),ui('Комментарий'),ui('Просмотр')]);self.table.setSelectionBehavior(QAbstractItemView.SelectRows);self.table.setSelectionMode(QAbstractItemView.ExtendedSelection);self.table.setEditTriggers(QAbstractItemView.NoEditTriggers)
        for i,scene in enumerate(self.order):
            row=self.original[scene];fact=self.facts.get(scene,{});units=fact.get('priority_units',[]);box=QComboBox()
            for title,val in choices:box.addItem(title,val)
            box.setCurrentIndex(box.findData(row['decision']))
            reason=QLineEdit('' if review and row['reason'] in RETAINED_REASONS else row['reason'])
            reason.setPlaceholderText(RETAINED_REASONS.get(row['reason'], ui('Причина исключения')))
            reason.setToolTip(reason.text());reason.textChanged.connect(reason.setToolTip)
            self.entries[scene]=(box,reason);comment=QLineEdit(row.get('comment') or '');self.comments[scene]=comment
            if 'PRIORITY_INPUT_ERROR' in fact.get('flags',[]):
                for widget in (box,reason,comment):widget.setEnabled(False)
            values=[fact.get('label',scene),join_text(', ', (str(u['N_anchor']) if u['N_anchor'] is not None else '—' for u in units)) or ui('нет AF488'),join_text(', ', (self.qc_title(u['QC']['state']) for u in units)) or ui('Нет AF488'),self.flags_text(fact),None,None,None,self.review_title(scene)]
            for j,text in enumerate(values):
                if text is not None:
                    item=QTableWidgetItem(text);item.setToolTip(scene if j==0 else text);self.table.setItem(i,j,item)
            self.table.setCellWidget(i,4,box);self.table.setCellWidget(i,5,reason);self.table.setCellWidget(i,6,comment)
            box.currentIndexChanged.connect(lambda *_,s=scene:self.decision_changed(s))
            box.activated.connect(lambda *_,s=scene:self.record_individual(s))
            reason.textChanged.connect(self.update_preview)
        for i,width in enumerate((225,83,110,190,144,159,118,112)):self.table.setColumnWidth(i,width)
        self.table.horizontalHeader().setSectionResizeMode(0,QHeaderView.Stretch)
        layout.addWidget(self.table,1);self.search.textChanged.connect(self.filter_rows);self.scope.currentIndexChanged.connect(self.filter_rows)
        self.detail=QPlainTextEdit();self.detail.setReadOnly(True);self.detail.setMaximumHeight(175);layout.addWidget(self.detail)
        self.inspect_button=QPushButton(ui('Открыть AF488 · XY / XZ / YZ'));self.inspect_button.clicked.connect(self.inspect)
        self.manual_button=QPushButton(ui('В очередь'));self.manual_button.clicked.connect(self.mark_manual)
        self.manual_button.setVisible(review)
        inspect_row=QHBoxLayout();self.inspect_variant=QComboBox();self.inspect_object=QComboBox()
        for box in (self.inspect_variant,self.inspect_object):compact_combo(box);inspect_row.addWidget(box,1)
        inspect_row.addWidget(self.inspect_button);inspect_row.addWidget(self.manual_button);layout.addLayout(inspect_row)
        self.table.currentCellChanged.connect(self.show_evidence)
        self.inspect_variant.currentIndexChanged.connect(self.show_variant)
        self.guarded=QCheckBox(ui('Дополнительно: только guard-qualified объекты'));self.guarded.setChecked(cohort['guarded']);layout.addWidget(self.guarded);self.guarded.setVisible(not review)
        self.error=QLabel();self.error.setWordWrap(True);layout.addWidget(self.error)
        buttons=QDialogButtonBox(QDialogButtonBox.Cancel)
        buttons.button(QDialogButtonBox.Cancel).setText(ui('Закрыть'))
        if review:
            self.draft_button=buttons.addButton(ui('Сохранить черновик'),QDialogButtonBox.ActionRole);self.draft_button.clicked.connect(self.save_draft)
        self.confirm_button=buttons.addButton(ui('Подтвердить и сохранить') if review else ui('Сохранить новую версию'),QDialogButtonBox.AcceptRole)
        self.confirm_button.setAutoDefault(False)
        buttons.accepted.connect(self.accept);buttons.rejected.connect(self.reject);layout.addWidget(buttons)
        self.author.textChanged.connect(self.update_preview)
        self.scope.setCurrentIndex(self.scope.findData('CANDIDATES' if review else 'ALL'))
        self.filter_rows()
        fit_available(self,1480,800);guard_form_wheels(self)

    def flags_text(self,fact):
        q=fact.get('queue',{})
        flags=q.get('reasons',fact.get('flags',[]))
        if 'PRIORITY_INPUT_ERROR' in fact.get('flags',[]):
            return FLAG_LABELS['PRIORITY_INPUT_ERROR']
        if fact.get('scene_id') in self.manual_scenes and 'MANUAL_REVIEW' not in flags:
            flags=[*flags,'MANUAL_REVIEW']
        return join_text(' · ', (FLAG_LABELS.get(flag,flag) for flag in flags)) or '—'

    @staticmethod
    def qc_title(state):
        return {'PASS':ui('Пройдена'),'FAIL':'FAIL','INDETERMINATE':ui('Неопределён'),
                'NOT_EVALUATED':ui('Недоступна')}.get(state,state)

    def is_reviewed(self,scene):
        return scene in self.reviewed or self.original[scene].get('reviewed',False)

    def review_title(self,scene):
        if self.entries[scene][0].currentData()=='REVIEW':return ui('на рассмотрении')
        if self.is_reviewed(scene):return ui('решение внесено')
        return ui('открыта в просмотрщике') if scene in self.viewed or self.original[scene].get('viewed_at') else ui('не просмотрена')

    def candidate(self,scene):
        return self.facts.get(scene,{}).get('candidate') or scene in self.manual_scenes

    def pending(self,scene):
        box,reason=self.entries[scene]
        decision=box.currentData()
        return (decision=='REVIEW' or self.candidate(scene) and not self.is_reviewed(scene)
                or decision=='EXCLUDE' and not (self.is_reviewed(scene) and reason.text().strip()))

    def set_scope(self,scope):
        self.search.clear()
        self.scope.setCurrentIndex(self.scope.findData(scope))

    def next_pending(self):
        pending=[i for i,scene in enumerate(self.order) if self.pending(scene)]
        if not pending:return
        current=self.table.currentRow()
        target=next((i for i in pending if i>current),pending[0])
        self.set_scope('PENDING')
        self.table.setCurrentCell(target,0)
        self.table.scrollToItem(self.table.item(target,0))

    def mark_manual(self):
        i=self.table.currentRow()
        if i<0 or self.table.isRowHidden(i):return
        scene=self.order[i]
        if self.candidate(scene) or not self.entries[scene][0].isEnabled():return
        box,_=self.entries[scene]
        box.setCurrentIndex(box.findData('REVIEW'))
        self.set_scope('CANDIDATES')
        self.table.setCurrentCell(i,0)
        self.table.scrollToItem(self.table.item(i,0))

    def filter_rows(self,*_):
        term=self.search.text().casefold().strip()
        scope=self.scope.currentData()
        first=None
        for i,scene in enumerate(self.order):
            fact=self.facts.get(scene,{})
            decision=self.entries[scene][0].currentData()
            in_scope=(scope=='ALL' or scope=='CANDIDATES' and (self.candidate(scene) or decision=='REVIEW') or
                      scope=='PENDING' and self.pending(scene) or scope=='UNKNOWN' and fact.get('unknown') or
                      scope=='EXCLUDED' and decision=='EXCLUDE' or
                      scope=='BLOCKED' and 'PRIORITY_INPUT_ERROR' in fact.get('flags',[]) or
                      scope=='DIRECT' and (fact.get('queue',{}).get('level')=='DIRECT' or scene in self.manual_scenes) or
                      scope=='MANUAL_REVIEW' and scene in self.manual_scenes or
                      scope in fact.get('queue',{}).get('reasons',[]))
            searchable=join_text(' ', ([scene]+[self.table.item(i,j).text() for j in (0,1,2,3)]+[self.entries[scene][1].text(),self.comments[scene].text()]))
            shown=bool(in_scope and term in searchable.casefold())
            self.table.setRowHidden(i,not shown)
            if shown and first is None:first=i
        i=self.table.currentRow()
        if first is None:
            self.table.setCurrentCell(-1,-1);self.show_evidence()
        elif i<0 or self.table.isRowHidden(i):
            self.table.setCurrentCell(first,0)
        self.update_preview()

    def update_preview(self,*_):
        if self.saving:return
        excluded=sum(box.currentData()=='EXCLUDE' for box,_ in self.entries.values())
        unresolved=sum(self.pending(scene) for scene in self.order)
        visible=sum(not self.table.isRowHidden(i) for i in range(len(self.order)))
        queue=sum(bool(self.candidate(scene)) for scene in self.order)
        message=ui('Сцен {0} · очередь {1} · показано {2} · в составе {3} · исключено {4} · требуют решения {5}',
                    (len(self.order)), (queue), (visible), (len(self.order) - excluded), (excluded), (unresolved))
        if self.input_errors:message+=ui(' · ошибки чтения AF488: {0}', (self.input_errors))
        self.preview.setText(message)
        self.next_button.setEnabled(bool(unresolved))
        if hasattr(self,'confirm_button'):
            self.confirm_button.setEnabled(bool(self.author.text().strip()) and (not self.review_mode or not (unresolved or self.input_errors)))
            tip=ui('Восстановите читаемые данные AF488') if self.input_errors else ui('Разрешите все нерешённые строки и укажите автора') if unresolved else ui('Сохранить подтверждённый состав всех каналов')
            self.confirm_button.setToolTip(tip)

    def decision_changed(self,scene):
        self.mark_reviewed(scene,'INDIVIDUAL')
        if self.review_mode:
            self.entries[scene][1].clear()
            self.entries[scene][1].setPlaceholderText(ui('Например, пропуски объектов в RAW'))
            self.show_variant()
        self.update_preview()

    def record_individual(self,scene):
        # Qt emits activated even when the user explicitly selects the
        # current INCLUDE. Merely showing the default does not record it.
        if self.review_mode and self.entries[scene][0].currentData()!='REVIEW':
            self.mark_reviewed(scene,'INDIVIDUAL')
            self.update_preview()

    def mark_viewed(self,scene):
        if scene in self.original:
            self.viewed[scene]=self.timestamp()
            self.table.item(self.row_indices[scene],7).setText(self.review_title(scene))

    def mark_reviewed(self,scene,origin=None):
        self.reviewed[scene]=self.timestamp()
        if origin:self.decision_origins[scene]=origin
        i=self.row_indices[scene];fact=self.facts.get(scene,{})
        if self.review_mode and not self.candidate(scene):
            self.manual_scenes.add(scene)
            priority=self.flags_text(fact)
            self.table.item(i,3).setText(priority);self.table.item(i,3).setToolTip(priority)
        state=self.review_title(scene)
        self.table.item(i,7).setText(state);self.table.item(i,7).setToolTip(state)
        if not self.review_mode and self.table.currentRow()==i:self.show_variant()

    def confirm_selected(self):
        from .qt_text import QMessageBox
        reason=self.batch_reason.text().strip()
        if (self.batch.currentData()=='EXCLUDE' or not self.review_mode and self.batch.currentData()!='REVIEW') and not reason:
            self.error.setText(ui('Укажите причину группового решения.'));return
        selected=sorted({i.row() for i in self.table.selectedIndexes() if not self.table.isRowHidden(i.row())})
        if not selected:self.error.setText(ui('Выберите строки сцен для подтверждения.'));return
        if any(not self.entries[self.order[i]][0].isEnabled() for i in selected):
            self.error.setText(ui('Сначала восстановите данные сцен с ошибкой входа.'));return
        if self.review_mode:
            labels=[self.table.item(i,0).text() for i in selected]
            message=QMessageBox(QMessageBox.Question,ui('Групповое решение'),
                ui('{0} · {1} сцен\n', (self.batch.currentText()), (len(labels)))+join_text('\n', (labels[:5]))+(ui('\nПолный список — в подробностях.') if len(labels)>5 else ''),
                QMessageBox.Yes|QMessageBox.No,self)
            message.setDetailedText(join_text('\n', (f'{self.table.item(i,0).text()} [{self.order[i]}]' for i in selected)))
            message.button(QMessageBox.Yes).setText(ui('Применить'))
            message.button(QMessageBox.No).setText(ui('Назад'))
            message.setDefaultButton(QMessageBox.No)
            if message.exec()!=QMessageBox.Yes:return
        for i in selected:
            scene=self.order[i];box,text=self.entries[scene]
            box.blockSignals(True);text.blockSignals(True)
            box.setCurrentIndex(box.findData(self.batch.currentData()));text.setText(reason);self.mark_reviewed(scene,'GROUP')
            box.blockSignals(False);text.blockSignals(False)
        self.error.clear();self.filter_rows()

    def show_evidence(self,*_):
        i=self.table.currentRow()
        with QSignalBlocker(self.inspect_variant):
            self.inspect_variant.clear()
            if 0<=i<len(self.order) and not self.table.isRowHidden(i):
                fact=self.facts.get(self.order[i],{})
                for u in fact.get('priority_units',[]):
                    if u.get('inspectable',True):
                        self.inspect_variant.addItem(join_text(' · ', (str(u.get(k) or '—') for k in ('mode','route')))+
                                                     ' · '+u['unit_key'][:8],u['unit_key'])
        self.show_variant()

    @staticmethod
    def show_number(value):
        return '—' if value is None else format(value,'.5g') if isinstance(value,float) else str(value)

    @staticmethod
    def show_percent(value):
        return '—' if value is None else f'{value:.1%}'

    @staticmethod
    def show_z(values):
        if not values:return '—'
        if len(values)==1:return str(values[0])
        if values==list(range(values[0],values[-1]+1)):return f'{values[0]}–{values[-1]} ({len(values)})'
        return join_text(', ', (map(str,values)))

    def show_variant(self,*_):
        i=self.table.currentRow()
        self.inspect_object.clear();self.inspect_object.addItem(ui('Обзор сцены'),None)
        self.inspect_button.setEnabled(bool(self.inspect_variant.count()))
        self.manual_button.setEnabled(False);self.detail.setToolTip('')
        if not 0<=i<len(self.order) or self.table.isRowHidden(i):
            self.detail.setPlainText(ui('В этом списке нет сцен. Для ручного просмотра откройте «Все сцены».'))
            self.inspect_object.setEnabled(False);return
        scene=self.order[i];fact=self.facts.get(scene,{});units=fact.get('priority_units',[])
        self.manual_button.setEnabled(not self.candidate(scene) and self.entries[scene][0].isEnabled())
        unit=next((u for u in units if u['unit_key']==self.inspect_variant.currentData()),units[0] if units else None)
        lines=[ui('Приоритет просмотра · {0}', (self.flags_text(fact)))]
        if fact.get('stale'):
            lines.append(ui('Просмотрите сцену снова, чтобы подтвердить решение по изменившимся данным.'))
        old=self.original[scene]
        if (not self.review_mode and old.get('reviewed') and scene not in self.reviewed
                and fact.get('evidence') and fact['evidence']!=old.get('evidence')):
            lines.append(ui('Сохранённое решение относится к предыдущей диагностике. Подтвердите его повторно для текущих данных.'))
        if unit is None:
            lines.append(ui('Данные AF488 отсутствуют. Якоря и признаки качества неизвестны.'))
        else:
            q=unit['QC'];p16='P16 · '+q['state']
            reasons=list(dict.fromkeys(q[key] for key in ('reason','diagnostics_reason') if q.get(key)))
            if reasons:p16+=' · '+join_text(', ', (reasons))
            if q.get('known_fraction') is not None:p16+=ui(' · охват ')+self.show_percent(q['known_fraction'])
            lines.append(p16)
            anchors,intersects=unit['N_anchor'],unit.get('N_intersect')
            core=ui('CORE · якоря {0} · пересекающих масок {1}', (self.show_number(anchors)), (self.show_number(intersects)))
            if unit.get('valid_empty') is True:core+=ui(' · валидная пустая маска')
            elif anchors==0 and intersects:core+=ui(' · есть маски без CORE-якорей')
            if unit.get('triage'):
                t=unit['triage'];v=self.show_number(t['volume_um3'])
                core+=ui(' · объём {0} мкм³', (v))
                if t.get('N_observability'):
                    core+=ui(' · усечение {0}/{1} якорей ({2})', (t['N_censored']), (t['N_observability']), (self.show_percent(t['censored_fraction'])))
                    core+=ui(' · контакт с границей опоры {0}', (t['N_boundary']))
                lines.append(core)
                if t['core_source_z']:
                    lines.append(ui('Исходный Z · CORE {0} · контекст {1} · приобретённые RAW {2}', (self.show_z(t['core_source_z'])), (self.show_z(t['context_source_z'])), (self.show_z(t['acquired_source_z']))))
                if t['depth']:
                    depth=join_text('  ', (f"{r['source_z']}={r['N_anchor']}" for r in t['depth']))
                    missing=t['depth_unlocated']
                    lines.append(ui('Якоря по исходному Z · {0}', (depth))+(ui(' · без позиции {0}', (missing)) if missing else ''))
                self.describe_measures(t,lines)
                group=t.get('group')
                if group:
                    anatomy=' · '+str(group['anatomy']) if group.get('anatomy') else ''
                    spacing=join_text(' × ', (self.show_number(p) for p in group['spacing_zyx_um']))
                    lines.append(ui('Группа · {0} · съёмка {1} · {2} / {3} · шаг ZYX {4} мкм · CORE {5} слоёв{6}',
                                     (group['generation'][:8]), (group['acquisition_family']), (group['route']), (group['assembly'][:8]), (spacing), (group['core_planes']), (anatomy)))
                    self.detail.setToolTip(join_text('\n', (f'{key} = {value}' for key,value in group.items())))
            else:lines.append(core)
            other=[FLAG_LABELS.get(flag,flag) for flag in fact.get('flags',[])
                   if flag not in fact.get('queue',{}).get('reasons',())]
            if other:lines.append(ui('Дополнительные признаки · ')+join_text(', ', (other)))
        self.inspect_object.setEnabled(self.inspect_object.count()>1 and bool(self.inspect_variant.count()))
        self.detail.setPlainText(join_text('\n', (lines)))

    def describe_measures(self,triage,lines):
        for name,title in MEASURE_LABELS.items():
            measure=triage['measures'][name]
            value=measure['value'];number=self.show_number;percent=self.show_percent
            if name=='density':
                detail=ui('{0} объектов/мм³ · {1} / {2} мкм³', (number(value)), (number(measure['numerator'])), (number(measure['denominator'])))
            elif name=='raw_range':
                detail=ui('{0} {1} · P10 {2}, P95 {3} · опора {4} мкм³', (number(value)), (measure['unit'] or ''), (number(measure['P10'])), (number(measure['P95'])), (number(measure['denominator'])))
            else:
                detail=(ui('{0}/{1} ({2}) · охват полных {3}/{4} ({5}) · всех якорей {6}',
                            (number(measure['numerator'])), (measure['denominator']), (percent(value)), (measure['denominator']), (measure['complete_objects']), (percent(measure['coverage_complete'])), (percent(measure['coverage_anchors']))))
                for obj in measure['objects']:
                    self.inspect_object.addItem(ui('ID {0} · {1} · {2}', (obj['id']), (title), (number(obj['value']))),obj['id'])
            reason=measure['reason'] or measure.get('rank_reason')
            if 'comparable_scenes' in measure:detail+=ui(' · группа n={0}', (measure['comparable_scenes']))
            if reason:detail+=' · '+MEASURE_REASONS.get(reason,reason)
            if 'rank' in measure:detail+=ui(' · ранг ')+percent(measure['rank'])
            lines.append(('● ' if measure.get('queue_flag') else '')+title+' · '+detail)

    def inspect(self):
        i=self.table.currentRow()
        if 0<=i<len(self.order):
            key=self.inspect_variant.currentData()
            label_id=self.inspect_object.currentData()
            if key and label_id is not None:self.objectRequested.emit(key,label_id)
            elif key:self.unitRequested.emit(key)
    def accept(self):
        from .qt_text import QMessageBox
        if not self.author.text().strip():self.error.setText(ui('Укажите автора решений.'));return
        if self.review_mode:
            self.empty_confirmed=False
            if self.input_errors:
                self.error.setText(ui('Восстановите читаемые данные AF488 перед подтверждением.'));return
            if any(self.pending(scene) for scene in self.order):
                self.error.setText(ui('Решите все строки очереди и укажите причину каждого исключения.'));return
            if all(box.currentData()=='EXCLUDE' for box,_ in self.entries.values()):
                answer=QMessageBox.question(self,ui('Пустой состав'),ui('Исключены все сцены. Подтвердить пустой состав?'),
                                            QMessageBox.Yes|QMessageBox.No,QMessageBox.No)
                if answer!=QMessageBox.Yes:return
                self.empty_confirmed=True
            self.saveRequested.emit(True)
            return
        elif any(not reason.text().strip() for _,reason in self.entries.values()):
            self.error.setText(ui('Укажите причину каждого решения.'));return
        super().accept()

    def save_draft(self):
        if not self.author.text().strip():self.error.setText(ui('Укажите автора решений.'));return
        self.saveRequested.emit(False)

    def set_saving(self,saving):
        self.saving=saving
        self.setEnabled(not saving)
        self.error.setText(ui('Проверяются доказательства и сохраняются решения…') if saving else '')

    def reject(self):
        if not self.saving:super().reject()

    def decisions(self):
        out={}
        for scene,(box,reason) in self.entries.items():
            old=self.original[scene];comment=self.comments[scene].text().strip();fact=self.facts.get(scene,{})
            text=reason.text().strip()
            if self.review_mode and not text and scene not in self.reviewed and old['reason'] in RETAINED_REASONS:
                text=old['reason']
            changed=scene in self.reviewed or box.currentData()!=old['decision'] or text!=old['reason'] or comment!=(old.get('comment') or '')
            reviewed=scene in self.reviewed or old.get('reviewed',False) or (changed and not self.review_mode)
            out[scene]={**old,'decision':box.currentData(),'reason':text,'comment':comment,'author':self.author.text().strip() if changed else old.get('author','OWNER_GUI'),'reviewed':reviewed,'reviewed_at':self.reviewed.get(scene,self.timestamp()) if reviewed and changed else old.get('reviewed_at'),'flags':fact.get('flags',old.get('flags',[])) if changed else old.get('flags',[]),'evidence':fact.get('evidence',old.get('evidence',[])) if changed else old.get('evidence',[]),'manual':scene in self.manual_scenes}
            if self.review_mode:
                out[scene]['decision_origin']=self.decision_origins.get(scene,old.get('decision_origin'))
                out[scene]['viewed_at']=self.viewed.get(scene,old.get('viewed_at'))
                if scene not in self.reviewed:
                    out[scene]['reviewed_at']=old.get('reviewed_at')
                    out[scene]['author']=old.get('author')
        return out

class AnalysisProfilesDialog(QDialog):
    def __init__(self,profiles,project_id,parent=None,*,sources=()):
        super().__init__(parent);self.setWindowTitle(ui('Профили Анализа'));self.resize(900,760);self.profiles=copy.deepcopy(profiles);self.sources=sources;self.project_id=project_id;layout=QVBoxLayout(self);label=QLabel(ui('Профили фиксируются в новой версии анализа. CHECK не используется для подбора guard/QC или cluster reference. Нет входа — показатель остаётся недоступен; raw и геометрия продолжают работать.'));label.setWordWrap(True);layout.addWidget(label);content=QWidget();self.form=QFormLayout(content);scroll=QScrollArea();scroll.setWidgetResizable(True);scroll.setWidget(content);layout.addWidget(scroll,1);self.labels={}
        for key,title in [('guard',ui('Эталон guard (TRAIN/calibration)')),('tissue',ui('Область ткани')),('route_qc',ui('QC-профиль маршрута')),('instrument',ui('Инструментальный стандарт')),('controls',ui('Независимые биологические контроли')),('contrast',ui('Gref и контрасты (до CHECK)')),('extrapolation',ui('Зарегистрированный перенос 40 мкм')),('anatomical_registration',ui('Анатомия / физическое пространство')),('TH_positivity',ui('TH positivity по контролям')),('counting_partition',ui('Неперекрывающаяся counting область'))]:
            row=QHBoxLayout();value=QLabel(self.profile_text(key));value.setWordWrap(True);choose=QPushButton(ui('Открыть профиль…'));clear=QPushButton(ui('Убрать'));choose.clicked.connect(lambda checked=False,k=key:self.choose(k));clear.clicked.connect(lambda checked=False,k=key:self.clear(k));row.addWidget(value,1);row.addWidget(choose);row.addWidget(clear);self.labels[key]=value;self.form.addRow(title,row)
        self.family=QLineEdit(self.profiles.get('acquisition_family',''));self.family.setPlaceholderText(ui('Только явно подтверждённая совместимая acquisition family'));self.form.addRow(ui('Сопоставимость сигнала'),self.family)
        self.what_if = QCheckBox(ui('Включить сценарную оценку 40 мкм'))
        self.form.addRow(self.what_if)
        self.area = QDoubleSpinBox()
        self.area.setDecimals(3)
        self.area.setRange(.001, 1e12)
        self.form.addRow(ui('Площадь целевого участка, мкм²'), self.area)
        self.transfer = QLineEdit()
        self.transfer.setPlaceholderText(ui('Связь наблюдаемой области с целевым участком'))
        self.form.addRow(ui('Соответствие областей'), self.transfer)
        self.assumptions = QLineEdit()
        self.assumptions.setPlaceholderText(ui('Явное допущение постоянства плотности / ограничения'))
        self.form.addRow(ui('Допущения 40 мкм'), self.assumptions)
        self.gradient = QDoubleSpinBox()
        self.gradient.setRange(0, 10)
        self.gradient.setSingleStep(.1)
        self.form.addRow(ui('Сценарный множитель плотности'), self.gradient)
        self.scenarios = QLineEdit()
        example = ui('Через точку с запятой. Пример 0,8; 1; 1,2')
        self.scenarios.setPlaceholderText(example)
        self.scenarios.setToolTip(example)
        self.form.addRow(ui('Чувствительность 40 мкм'), self.scenarios)
        self._load_extrapolation(self.profiles.get('extrapolation'))
        guard=QPushButton(ui('Создать эталон размеров из зарегистрированных TRAIN GT…'));guard.clicked.connect(self.TRAIN_guard);self.form.addRow(guard);self.guard_task=None
        tissue=QPushButton(ui('Зарегистрировать: вся наблюдаемая область — ткань…'));tissue.clicked.connect(self.whole_tissue);self.form.addRow(tissue)
        tissue_map=QPushButton(ui('Привязать бинарную карту ткани к сцене…'));tissue_map.clicked.connect(self.add_tissue_map);self.form.addRow(tissue_map)
        tissue_export=QPushButton(ui('Сохранить профиль ткани для сводки…'));tissue_export.clicked.connect(self.export_tissue);self.form.addRow(tissue_export)
        self.reference_group=QComboBox();self.reference_group.addItem(ui('Авто: единственный вариант; иначе выбор обязателен'),None)
        from .analysis_sources import analysis_groups
        for d in sources:
            groups=analysis_groups(d);items={groups[u['key']]:u for u in d['units']}
            for key,u in sorted(items.items()):self.reference_group.addItem(u.get('mode','UNKNOWN')+' · '+u.get('method','')+' · '+key[-12:],key)
        self.reference_group.setCurrentIndex(max(0,self.reference_group.findData(profiles.get('cluster_reference_group'))));self.form.addRow(ui('Единый cluster reference'),self.reference_group)
        environment=QPushButton(ui('Выбрать проверенную среду PCA/GMM…'));environment.clicked.connect(self.choose_environment);self.form.addRow(environment)
        models=QPushButton(ui('Использовать замороженную модель кластеров…'));models.clicked.connect(self.choose_cluster_model);self.form.addRow(models);self.models_label=QLabel(self.models_text());self.models_label.setWordWrap(True);self.form.addRow(self.models_label);clear_models=QPushButton(ui('Убрать внешние cluster-модели'));clear_models.clicked.connect(self.clear_cluster_models);self.form.addRow(clear_models)
        contrast=QPushButton(ui('Зафиксировать Gref/Gstar из имеющихся TRAIN-сборок…'));contrast.clicked.connect(self.register_contrast);self.form.addRow(contrast)
        self.error=QLabel();self.error.setWordWrap(True);layout.addWidget(self.error);buttons=QDialogButtonBox(QDialogButtonBox.Save|QDialogButtonBox.Cancel);buttons.button(QDialogButtonBox.Save).setText(ui('Сохранить профили'));buttons.button(QDialogButtonBox.Cancel).setText(ui('Отмена'));buttons.accepted.connect(self.accept);buttons.rejected.connect(self.reject);layout.addWidget(buttons)
        self.scenarios.textEdited.connect(self.error.clear)
        fit_available(self,900,760);guard_form_wheels(self)
    def profile_text(self,key):
        if key=='route_qc' and self.profiles.get('xy_qc_profiles'):
            values=dict(self.profiles['xy_qc_profiles'])
            if self.profiles.get(key):
                value=self.profiles[key];values.setdefault(value.get('target','488_soma'),value)
            return join_text(' · ', (f"{target} {value['id'][:10]}" for target,value in sorted(values.items())))
        if key=='tissue' and (self.profiles.get(key) or {}).get('kind')=='MAP':
            value=self.profiles[key]
            return ui('Бинарные карты · {0} сцен · {1}', (len(value['scenes'])), (value['id'][:12]))
        value=self.profiles.get(key);return ((value.get('kind','')+' · ') if value.get('kind') else '')+(value.get('name') or value.get('id','')[:16]) if value else ui('Не задан · зависимые показатели недоступны')
    def choose(self,key):
        from .qt_text import QFileDialog
        schemas=dict(counting_partition='compass.analysis-counting-partition/1',guard='compass.guard-reference/1',tissue='compass.analysis-tissue/1',route_qc='compass.analysis-qc-profile/1',instrument='compass.analysis-instrument-reference/1',controls='compass.analysis-control-reference/1',contrast='compass.analysis-contrast-profile/1',extrapolation='compass.analysis-extrapolation-profile/1',anatomical_registration='compass.analysis-registration/1',TH_positivity='compass.analysis-TH-positivity/1')
        path,_=QFileDialog.getOpenFileName(self,ui('Выберите сохранённый профиль'),'','JSON (*.json)')
        if not path:return
        try:
            value=read(path)
            if key=='route_qc':
                from .analysis_xy_qc_contracts import set_profile,validate_profile,XY_PROFILES
                validate_profile(value)
                require(value['schema'] not in XY_PROFILES or value['project_id']==self.project_id,
                        'QC_PROFILE_INVALID',ui('Выбран профиль другого проекта.'))
                set_profile(self.profiles,value)
            else:
                verify_sealed(value,schemas[key])
                if key=='tissue':
                    require(value['project_id']==self.project_id,'ANALYSIS_TISSUE_BINDING',ui('Выбрана карта другого проекта.'))
                if key == 'extrapolation':
                    self._load_extrapolation(value)
                self.profiles[key]=value
            if key=='guard':
                from .measurement_guard import validate_reference
                validate_reference(value)
            if key in ('instrument','controls'):
                target=value.get('target');require(target in TARGETS,'ANALYSIS_PROFILE',ui('Нужен канал зарегистрированного профиля.'));self.profiles.setdefault('instruments' if key=='instrument' else 'controls_by_target',{})[target]=value
                if key=='controls' and value.get('metric_id') and value.get('domain_id'):self.profiles.setdefault('controls_by_metric',{})[join_text('|', ((target,value['metric_id'],value['domain_id'])))]=value
            self.labels[key].setText(self.profile_text(key));self.error.clear()
        except Exception as error:self.error.setText(diagnostic(error))
    def clear(self,key):
        self.profiles.pop(key,None)
        if key=='route_qc':self.profiles.pop('xy_qc_profiles',None)
        if key in ('instrument','controls'):self.profiles.pop('instruments' if key=='instrument' else 'controls_by_target',None)
        if key=='controls':self.profiles.pop('controls_by_metric',None)
        if key == 'extrapolation':
            self._load_extrapolation(None)
        self.labels[key].setText(self.profile_text(key))

    def _load_extrapolation(self, value):
        profile = value or {}
        multipliers = [entry['density_multiplier'] for entry in profile.get('scenarios', [])]
        area = profile.get('target_area_um2')
        self.what_if.setChecked(profile.get('kind') == 'WHAT_IF')
        self.area.setValue(10000. if area is None else area)
        self.transfer.setText(profile.get('domain_correspondence') or '')
        self.assumptions.setText(profile.get('representativeness') or '')
        self.gradient.setValue(profile.get('density_multiplier', 1.))
        self.scenarios.setText('; '.join(decimal_text(value) for value in multipliers))
        self._extrapolation_fields = self._what_if_inputs(multipliers)

    def _what_if_inputs(self, multipliers):
        return (self.area.value(), self.transfer.text().strip(), self.assumptions.text().strip(),
                self.gradient.value(), multipliers)
    def choose_environment(self):
        from .qt_text import QFileDialog
        from .analysis_clusters import runtime
        path,_=QFileDialog.getOpenFileName(self,ui('Python отдельной проверенной среды Анализа'),'','Python (python python3 python3.12)')
        if not path:return
        try:runtime(path);self.profiles['cluster_python']=path;self.error.setText(ui('Среда PCA/GMM проверена: ')+path)
        except Exception as error:self.error.setText(diagnostic(error))
    def models_text(self):return ui('Замороженные модели: ')+(join_text(', ', (sorted(self.profiles.get('cluster_models',{})))) or ui('нет; fitting по выбранному reference'))
    def clear_cluster_models(self):self.profiles.pop('cluster_models',None);self.models_label.setText(self.models_text())
    def choose_cluster_model(self):
        from .qt_text import QFileDialog
        from .analysis_clusters import read_model
        path,_=QFileDialog.getOpenFileName(self,ui('Замороженный cluster-model.json с его commit/NPZ'),'','JSON (*.json)')
        if not path:return
        try:
            model=read_model(path);require(model['state']=='FITTED','ANALYSIS_CLUSTER_MODEL',ui('Нужна fitted numerical модель.'));key=model['target']+':'+model['feature_mode'];self.profiles.setdefault('cluster_models',{})[key]=file_binding(path);self.models_label.setText(self.models_text());self.error.clear()
        except Exception as error:self.error.setText(diagnostic(error))
    def register_contrast(self):
        from .analysis_contrasts import contrast_profile
        choices={t:{} for t in TARGETS}
        for d in self.sources:
            for u in d['units']:
                if u.get('role')=='TRAIN' and u.get('state')=='READY' and u.get('profile_sha256'):choices[u['target']][u['profile_sha256']]=u.get('method','')+' · '+u['profile_sha256'][:12]
        if not any(choices.values()):self.error.setText(ui('Нужны полученные TRAIN-сборки с закреплёнными параметрами. CHECK не задаёт Gref/Gstar.'));return
        dialog=QDialog(self);dialog.setWindowTitle(ui('Заморозить условия сравнения по TRAIN'));layout=QVBoxLayout(dialog);form=QFormLayout();layout.addLayout(form);entries={}
        for target,profiles in choices.items():
            if not profiles:continue
            row=[]
            for label in ('Gref','Gstar'):
                box=QComboBox()
                for key,title in sorted(profiles.items()):box.addItem(title,key)
                form.addRow(target+' · '+label,box);row.append(box)
            entries[target]=row
        mode=QComboBox();mode.addItems(['ADAPTIVE','FIXED_100']);form.addRow(ui('Режим FT'),mode);buttons=QDialogButtonBox(QDialogButtonBox.Save|QDialogButtonBox.Cancel);buttons.accepted.connect(dialog.accept);buttons.rejected.connect(dialog.reject);layout.addWidget(buttons)
        if dialog.exec():
            self.profiles['contrast']=contrast_profile({t:r[0].currentData() for t,r in entries.items()},{t:r[1].currentData() for t,r in entries.items()},source_hashes=[e['sha256'] for d in self.sources for e in d['evidence']],FT_mode=mode.currentText());self.labels['contrast'].setText(self.profile_text('contrast'))
    def TRAIN_guard(self):
        from .qt_text import QFileDialog
        from .measurement_guard import reference_from_TRAIN
        from .adaptive_ui import Task
        if self.guard_task and self.guard_task.isRunning():return
        paths,_=QFileDialog.getOpenFileNames(self,ui('reference.json полной TRAIN GT · CHECK не допускается'),'','JSON (*.json)')
        if not paths:return
        self.guard_task=Task(lambda:reference_from_TRAIN(paths,project_id=self.project_id),self)
        self.guard_task.done.connect(self.guard_ready);self.guard_task.failed.connect(lambda e:self.error.setText(diagnostic(e)));self.guard_task.start()
    def guard_ready(self,profile):self.profiles['guard']=profile;self.labels['guard'].setText(self.profile_text('guard'));self.error.setText(ui('Эталон размеров сохранён для нового плана; прежние результаты не пересчитываются.'))
    def closeEvent(self,event):
        if self.guard_task and self.guard_task.isRunning():self.error.setText(ui('Дождитесь проверки профиля.'));event.ignore();return
        event.accept()
    def reject(self):
        if self.guard_task and self.guard_task.isRunning():self.error.setText(ui('Дождитесь проверки профиля.'));return
        super().reject()
    def whole_tissue(self):
        from .qt_text import QInputDialog
        reason,ok=QInputDialog.getText(self,ui('Подтверждённая область ткани'),ui('Основание whole-domain tissue (не выводится из яркости каналов):'))
        if not ok or not reason.strip():return
        uncertainty,ok=QInputDialog.getText(self,ui('Неопределённость ткани'),ui('Неопределённость/ограничение этой декларации:'))
        if not ok or not uncertainty.strip():return
        self.profiles['tissue']=register_tissue(self.project_id,authority=reason.strip(),uncertainty=uncertainty.strip());self.labels['tissue'].setText(self.profile_text('tissue'))
    def add_tissue_map(self):
        from .qt_text import QFileDialog, QInputDialog
        from .adaptive_ui import Task
        if self.guard_task and self.guard_task.isRunning():return
        previous=self.profiles.get('tissue')
        if previous and previous['kind']!='MAP':
            self.error.setText(ui('Сначала уберите общую декларацию ткани.'));return
        units=[u for descriptor in self.sources for u in descriptor['units']]
        scenes={u['scene_id']:u['grid'] for u in units if u['role']=='PROJECT' and u['state']=='READY'}
        if not scenes:
            self.error.setText(ui('Сначала подключите готовые маски PROJECT.'));return
        scene,ok=QInputDialog.getItem(self,ui('Привязка карты ткани'),ui('Сцена PROJECT'),sorted(scenes),0,False)
        if not ok:return
        path,_=QFileDialog.getOpenFileName(self,ui('Бинарная карта, уже совмещённая со сценой'),'','TIFF (*.tif *.tiff)')
        if not path:return
        grid=scenes[scene]
        z=join_text(', ', (map(str,grid['context_source_z'])))
        text=(ui('Сцена {0} · XY {1}\nПриобретённые Z: {2}\nШаг ZYX, мкм {3} · начало XYZ, мкм {4}\nУкажите источник карты и основание точного совмещения с этой сеткой.',
                  (scene), (grid['shape_yx']), (z), (grid['spacing_zyx_um']), (grid['origin_xyz_um'])))
        authority,ok=QInputDialog.getMultiLineText(self,ui('Подтвердить совмещение'),text)
        if not ok or not authority.strip():return
        uncertainty,ok=QInputDialog.getText(self,ui('Неопределённость карты ткани'),ui('Укажите ограничения карты и совмещения'))
        if not ok or not uncertainty.strip():return
        self.guard_task=Task(lambda:register_tissue_map(self.project_id,units,scene,path,authority=authority.strip(),
                            uncertainty=uncertainty.strip(),previous=previous),self)
        def ready(profile):
            self.profiles['tissue']=profile;self.labels['tissue'].setText(self.profile_text('tissue'));self.error.clear()
        self.guard_task.done.connect(ready);self.guard_task.failed.connect(lambda e:self.error.setText(diagnostic(e)))
        self.error.setText(ui('Проверяется бинарная карта ткани…'));self.guard_task.start()
    def export_tissue(self):
        from .qt_text import QFileDialog
        value=self.profiles.get('tissue')
        if not value:
            self.error.setText(ui('Сначала зарегистрируйте опору ткани.'));return
        path,_=QFileDialog.getSaveFileName(self,ui('Сохранить опору ткани'),'tissue-profile.json','JSON (*.json)')
        if path:atomic_json(path,value)
    def accept(self):
        if self.guard_task and self.guard_task.isRunning():
            self.error.setText(ui('Дождитесь проверки профиля.'));return
        profile = self.profiles.get('extrapolation') or {}
        if self.what_if.isChecked():
            try:
                multipliers = parse_decimal_list(self.scenarios.text())
                if any(value < 0 for value in multipliers):
                    raise ValueError("Negative multiplier")
            except ValueError:
                self.error.setText(ui('Введите конечные неотрицательные множители через точку с запятой.'))
                return
            inputs = self._what_if_inputs(multipliers)
            area, transfer, assumptions, gradient, multipliers = inputs
            if not transfer or not assumptions:
                self.error.setText(ui('Укажите соответствие областей и допущения сценария.'))
                return
            if profile.get('kind') != 'WHAT_IF' or inputs != self._extrapolation_fields:
                self.profiles['extrapolation'] = sealed(dict(
                    schema='compass.analysis-extrapolation-profile/1', kind='WHAT_IF', target_area_um2=area,
                    domain_correspondence=transfer, representativeness=assumptions, density_multiplier=gradient,
                    shrinkage=None, sampling='OWNER_DECLARED_SCENARIO_NOT_STEREOLOGY',
                    scenarios=[dict(name='density ×'+str(value), density_multiplier=value) for value in multipliers],
                ))
        elif profile.get('kind') != 'SUPPORTED_TRANSFER':
            self.profiles.pop('extrapolation', None)
        if self.reference_group.currentData():self.profiles['cluster_reference_group']=self.reference_group.currentData()
        else:self.profiles.pop('cluster_reference_group',None)
        if self.family.text().strip():self.profiles['acquisition_family']=self.family.text().strip()
        else:self.profiles.pop('acquisition_family',None)
        super().accept()
