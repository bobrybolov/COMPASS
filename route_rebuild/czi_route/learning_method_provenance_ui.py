"""Display applied operators and their TRAIN evidence in the experiment."""

from .ui_text import ui, join_text
from pathlib import Path

from PySide6.QtCore import QTimer
from PySide6.QtWidgets import QHBoxLayout, QVBoxLayout
from .qt_text import QComboBox, QFileDialog, QFormLayout, QLabel, QLineEdit, QTabWidget, QWidget

from .analysis_contracts import TARGETS
from .experiment_cluster_ui import ClusterTaskDialog, MARKERS, number, show_json
from .experiment_comparison_ui import button, populate, table
from .experiment_fluorometry_view import COLORS, Plot
from . import experiment_clusters as C
from . import learning_method_provenance as H

STATUS={
    'VERIFIED_LOCAL_BYTES':ui('SHA весов проверен локально'),
    'VERIFIED_ON_SERVER_IN_M01':ui('SHA весов проверен на сервере'),
    'WEIGHTS_NOT_AVAILABLE_FOR_BYTE_CHECK':ui('байты весов недоступны'),
    'CALIBRATED_HERE':ui('Сшивка подобрана здесь'),
    'TRANSFERRED':ui('Сшивка перенесена'),
    'Z_SELECTION_UNKNOWN':ui('Подбор сшивки неизвестен'),
    'EPOCH_LOSS_LR_UNAVAILABLE':ui('Журнал loss и LR по эпохам отсутствует'),
    'TRAINING_DATE_UNKNOWN':ui('Дата обучения отсутствует в журнале'),
    'WAIT_TRAINING_JOURNAL_FOR_APPLIED_WEIGHT':ui('Ожидается журнал применённых весов'),
    'INITIAL_WEIGHTS_SHA_UNKNOWN':ui('Неизвестен SHA начальных весов'),
    'BASE_SHA_UNKNOWN':ui('Неизвестен SHA BASE'),
    'TRAIN_SELECTION_JOURNAL_INCOMPLETE':ui('Неполная запись выбора на TRAIN'),
}



class HistoryDialog(ClusterTaskDialog):
    def __init__(self,root,parent=None,*,project_id=None):
        super().__init__(root,parent)
        self.project_id=project_id
        self.setWindowTitle(ui('COMPASS · Модели · Происхождение'))
        self.resize(1340,880)
        outer=QVBoxLayout(self)
        self.content=QWidget()
        outer.addWidget(self.content,1)
        layout=QVBoxLayout(self.content)
        bar=QHBoxLayout()
        layout.addLayout(bar)
        self.project=QComboBox()
        self.project.setObjectName('methodProject')
        self.channel=QComboBox()
        self.channel.setObjectName('methodChannel')
        for t in TARGETS:
            self.channel.addItem(MARKERS[t],t)
        self.project.currentIndexChanged.connect(self.project_changed)
        self.channel.currentIndexChanged.connect(self.render)
        bar.addWidget(self.project)
        bar.addWidget(self.channel)
        self.revisions=QComboBox()
        self.revisions.setObjectName('methodHistoryRevision')
        self.revisions.activated.connect(self.open_revision)
        bar.addWidget(self.revisions,1)
        self.update_button=button(ui('Проверить и закрепить'),self.compute,bar,'methodInspect')
        self.inputs={}
        form=QFormLayout()
        layout.addLayout(form)
        for key,label in [('snapshot',ui('Снимок с применёнными масками')),('models',ui('Коллекция моделей / возврат')),
                          ('Z',ui('Выбор Z-сшивки')),('CHECK',ui('План CHECK'))]:
            row=QHBoxLayout()
            edit=QLineEdit()
            edit.setObjectName('methodInput'+key)
            self.inputs[key]=edit
            row.addWidget(edit,1)
            button(ui('Открыть…'),lambda _,k=key:self.pick(k),row)
            form.addRow(label,row)
        self.note=QLabel()
        self.note.setObjectName('methodNotes')
        self.note.setWordWrap(True)
        layout.addWidget(self.note)
        self.tabs=QTabWidget()
        self.tabs.setObjectName('methodTabs')
        layout.addWidget(self.tabs,1)
        p=self.page(ui('Обучение'))
        self.plot=Plot()
        p.addWidget(self.plot)
        self.train=table((ui('Вариант'),ui('Эпоха'),'Fold',ui('Стек TRAIN'),'AP50','AP75',ui('Решение')))
        self.train.setObjectName('methodEpochs')
        p.addWidget(self.train,1)
        self.optimizer=table((ui('SHA веса'),ui('Стадия'),ui('Эпоха'),ui('Обновлений'),'LR min','LR max','Loss'))
        self.optimizer.setObjectName('methodOptimizer')
        p.addWidget(self.optimizer,1)
        p=self.page(ui('Выбор Z на TRAIN'))
        self.z_note=QLabel()
        self.z_note.setObjectName('methodZDecision')
        self.z_note.setWordWrap(True)
        p.addWidget(self.z_note)
        self.assembly=table((ui('Метод'),ui('Кандидат'),ui('Профиль'),ui('Стек TRAIN'),'AP50','AP75',ui('Предел AP75'),
                              'Split / max','Merge / max',ui('Ошибка N / max'),ui('Решение')))
        self.assembly.setObjectName('methodCandidates')
        self.assembly.cellDoubleClicked.connect(self.candidate)
        p.addWidget(self.assembly)
        p=self.page(ui('Фактически применено'))
        self.applied=table((ui('Поле'),ui('Метод'),ui('Веса SHA'),ui('Профиль Z'),ui('Выпуск'),ui('Генерация'),ui('Сверка')))
        self.applied.setObjectName('methodApplied')
        self.applied.cellDoubleClicked.connect(self.field)
        p.addWidget(self.applied)
        p=self.page(ui('CHECK · наблюдения'))
        self.checks=table((ui('Исходный стек'),'GT SHA',ui('Доступность GT')))
        self.checks.setObjectName('methodChecks')
        p.addWidget(self.checks)
        bar=QHBoxLayout()
        outer.addLayout(bar)
        self.message=QLabel()
        self.message.setWordWrap(True)
        self.message.setObjectName('methodStatus')
        bar.addWidget(self.message,1)
        self.stop=button(ui('Остановить'),self.stop_now,bar)
        self.stop.setEnabled(False)
        self.state={}
        self.value=None
        self.initial_revision=False
        self.channel_data={}
        self.candidate_records=[]
        self.run(lambda _:C.context(self.root),self.initial,ui('Читаю историю эксперимента…'))

    def page(self,title):
        w=QWidget()
        layout=QVBoxLayout(w)
        self.tabs.addTab(w,title)
        return layout

    def pick(self,key):
        filename,_=QFileDialog.getOpenFileName(self,ui('Выберите исходный документ'),'',
                                                'JSON (*.json)')
        if filename:
            self.inputs[key].setText(filename)

    def initial(self,value):
        manager,self.state,_=value
        self.project.blockSignals(True)
        for pid,r in sorted(manager['projects'].items(),key=lambda v:v[1]['title']):
            self.project.addItem(r['title'],pid)
        if self.project_id in manager['projects']:
            self.project.setCurrentIndex(self.project.findData(self.project_id))
        self.project.blockSignals(False)
        self.set_project()
        self.message.setText(ui('Выберите снимок и архивы. Сохранённую историю можно открыть из списка.'))
        if self.revisions.count()>1:
            self.revisions.setCurrentIndex(1)
            self.initial_revision=True

    def after_task(self):
        self.update_button.setEnabled(not (self.root/'PORTABLE.json').exists())
        if self.initial_revision:
            self.initial_revision=False
            QTimer.singleShot(0,self.open_revision)

    def set_project(self,wipe=False):
        pid=self.project.currentData()
        saved=self.state.get('bindings',{}).get(pid,[])
        if wipe:
            for edit in self.inputs.values():
                edit.clear()
        if saved:
            self.inputs['snapshot'].setText(saved[-1]['sources']['dataset'])
        self.revisions.clear()
        self.revisions.addItem(ui('Сохранённая история'),None)
        for row in sorted(self.state.get(H.SLOT,{}).values(),key=lambda r:r['order'],reverse=True):
            if row['project_id']==pid:
                self.revisions.addItem(ui('{0} · {1}', (row['order']), (row['id'][:16])),row['id'])

    def project_changed(self,*_):
        if self.task:
            return
        self.set_project(wipe=True)
        self.value=None
        self.render()
        if self.revisions.count()>1:
            self.revisions.setCurrentIndex(1)
            self.open_revision()

    def open_revision(self,*_):
        ident=self.revisions.currentData()
        if ident:
            self.run(lambda _:C.E.load(self.root,self.state[H.SLOT][ident],H.SCHEMA),self.show_history,ui('Читаю закреплённую историю…'))

    def compute(self):
        paths={k:v.text().strip() or None for k,v in self.inputs.items()}
        if not paths['snapshot']:
            self.message.setText(ui('Выберите численный снимок проекта.'))
            return
        pid=self.project.currentData()
        def work(cancel):
            _,_,expected=C.context(self.root)
            result=H.inspect(self.root,paths['snapshot'],collection=paths['models'],selection=paths['Z'],
                             check_plan=paths['CHECK'],cancel=cancel)
            from .core import check_cancel
            check_cancel(cancel)
            if result['project_id']!=pid:
                raise ValueError(ui('Снимок относится к другому животному в реестре.'))
            return result,H.publish(self.root,result,expected)
        def done(output):
            result,self.state=output
            self.set_project()
            self.revisions.setCurrentIndex(self.revisions.findData(result['id']))
            self.show_history(result)
        self.run(work,done,ui('Сверяю исходные SHA, TRAIN-журналы и применение…'))

    def show_history(self,value):
        self.value=value
        self.render()
        self.message.setText(ui('Закреплённая история · ')+value['id'][:16])

    def render(self,*_):
        target=self.channel.currentData()
        self.channel_data=c=((self.value or {}).get('channels') or {}).get(target,{})
        h=c.get('training',[])
        self.note.setText(join_text(' · ', (
            [ui('Эпоха {0} · вес {1} · ', (a.get('epochs') or '—'), ((a.get('model_sha256') or '—')[:14]))
             +STATUS.get(a.get('weight_state'),ui('журнал ожидается'))
             +(' · '+a['reported_at'][:10] if a.get('reported_at') else '') for a in h]
             +[ui('{0} полей · ', (len(c.get('fields', ()))))+STATUS.get(c.get('Z_basis'),ui('сшивка ожидается'))]+
             ([ui('Настройки победителя совпадают на всех полях')] if c.get('selection_matches_all_fields') else []))))
        self.note.setToolTip(join_text('\n', (STATUS.get(g,g) for a in h for g in a.get('gaps',[]))))
        points=[]
        epochs=[]
        optimizer=[]
        lines={}
        for trace in h:
            for v in trace.get('validation',[]):
                epochs.append((v['candidate'],v['epoch'],v['fold'],v['source'],number(v['AP50']),
                               number(v['AP75']),
                               ui('Выбрана эпоха') if v['epoch']==trace['epochs'] and v['candidate']==trace['selected_candidate']
                               else ui('Допущен на TRAIN') if v['admitted'] else ui('Отклонён на TRAIN')))
                if v['AP50'] is not None:
                    j=0 if v['fold'] in ('A_to_B','FOLD_1') else 1
                    color=COLORS[j]
                    points.append((v['epoch'],v['AP50'],color))
                    lines.setdefault((trace['model_sha256'],v['candidate'],v['fold']),[]).append(points[-1])
            for v in trace.get('optimizer_epochs',[]):
                optimizer.append((trace['model_sha256'][:12],v['fold'],v['epoch'],v['updates_observed'],
                                  number(v['lr_min']),number(v['lr_max']),number(v['loss_mean'])))
        self.plot.show_data(points,ui('Эпоха · AP50 · синий — 1-й TRAIN fold, оранжевый — 2-й'),
                            lines=list(lines.values()))
        populate(self.train,epochs)
        populate(self.optimizer,optimizer)
        candidates=[]
        self.candidate_records=[]
        selection=c.get('Z_selection') or {}
        decision=selection.get('decision') or {}
        why={'FIXED_METHOD_PRIORITY':ui('равные значения, порядок G0 → G1 → uSegment3D'),
             'MAX_EQUAL_TRAIN_MEAN_AP50':ui('наибольшее среднее AP50 на двух TRAIN')}.get(decision.get('reason'))
        self.z_note.setText(ui('Победитель {0} · AP50 {1} · {2}', (decision['winner']), (number(decision['mean_AP50'])), (why))
                            if why else ui('Нет подтверждённой записи о выборе Z на TRAIN.'))
        self.z_note.setToolTip(str(selection.get('selected_profile_sha256','')))
        for candidate in sorted(selection.get('candidates',[]),key=lambda r:not r['winner']):
            for r in candidate['observations'] or [{}]:
                a,b=r.get('scores') or {},r.get('limits') or {}
                pairs=[f'{number(a[k])} / {number(b[k+"_max"])}' if k in a else None for k in ('split','merge','count')]
                candidates.append((candidate['method'],candidate['candidate']+1,candidate['candidate_sha256'][:12],r.get('source'),
                                  number(a.get('AP50')),number(a.get('AP75')),number(b.get('AP75_min')),*pairs,
                                  ui('Победитель TRAIN') if candidate['winner'] else ui('Допуск') if candidate['admitted']
                                  else ui('Нет оценки') if not a else ui('Отклонён')))
                self.candidate_records.append(candidate)
        populate(self.assembly,candidates)
        populate(self.applied,[(r['scene_id'],r['method'],(r['model_sha256'] or '')[:14],
                               (r['profile_sha256'] or '')[:14],(r['channel_release_id'] or '')[:14],
                               (r['generation_id'] or '')[:14],
                               ui('Совпало с TRAIN') if r['selection_matches_application'] else
                               ui('Другой профиль') if selection else ui('Сверка ожидается'))
                               for r in c.get('fields',[])])
        populate(self.checks,[(r['scene_id'],r['gt_sha256'],
                              {'VERIFIED_GT_BYTES':ui('GT проверена'),'GT_DIGEST_DECLARED_ONLY':ui('SHA есть, байты GT не проверены'),
                               'GT_DIGEST_UNKNOWN':ui('Нет SHA GT')}.get(r['gt_state'])) for r in (c.get('CHECK') or {}).get('fields',[])])

    def candidate(self,i,_):
        if 0<=i<len(self.candidate_records):
            show_json(self,ui('Исходные параметры и оценки TRAIN'),self.candidate_records[i])

    def field(self,i,_):
        fields=self.channel_data.get('fields',[])
        if 0<=i<len(fields):
            row=fields[i]
            proof=self.channel_data.get('Z_selection') if row['selection_matches_application'] else None
            show_json(self,ui('Фактически применённый оператор'),dict(поле=row,параметры=(
                proof.get('selection_parameters',proof.get('applied_parameters')) if proof else None)))
