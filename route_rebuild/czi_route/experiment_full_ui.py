"""Operator entry for declared full datasets. Reuses the D08 question and publication."""

from .ui_text import ui, join_text, diagnostic
from pathlib import Path

from PySide6.QtCore import Qt, QUrl
from PySide6.QtGui import QDesktopServices
from PySide6.QtWidgets import QDialogButtonBox, QGridLayout, QHBoxLayout, QVBoxLayout
from .qt_text import QComboBox, QDialog, QFileDialog, QLabel, QListWidget, QListWidgetItem, QPlainTextEdit, QPushButton, QTabWidget, QWidget

from . import experiment_comparison as C, experiment_full_comparison as F, experiment_measurement_registry as R
from .analysis_contracts import atomic_json, file_hash, read, require
from .core import TARGETS
from .experiment_comparison_sources_ui import METRIC_NAMES, passport, view
from .experiment_full_report import input_action
from .experiment_qt import button
from .route_layout import fit_available

CHANNELS=dict(zip(TARGETS,('AF488','AF647','DAPI')))


class Scope(QDialog):
    def __init__(self,parent,members,prior,targets,primary,reports):
        super().__init__(parent)
        self.setWindowTitle(ui('Состав полного сравнения'))
        area=QGridLayout(self)
        self.boxes=[]
        choices=(
            (ui('Животные'),[(m['label']+' · '+passport(m['values']),p) for p,m in members.items()],
             set((prior or {}).get('projects',members))),
            (ui('Каналы'),[(name,t) for t,name in CHANNELS.items()],set(targets)),
            (ui('Показатели D07'),[(METRIC_NAMES.get(k,k),k) for k in R.METRICS],
             set((prior or {}).get('metrics',R.METRICS))),
        )
        for i,(title,items,selected) in enumerate(choices):
            area.addWidget(QLabel(title),0,i)
            box=QListWidget()
            box.setObjectName(('fullScopeProjects','fullScopeChannels','fullScopeMetrics')[i])
            for label,key in items:
                entry=QListWidgetItem(label)
                entry.setData(Qt.UserRole,key)
                entry.setCheckState(Qt.Checked if key in selected else Qt.Unchecked)
                box.addItem(entry)
            self.boxes.append(box)
            area.addWidget(box,1,i)
        self.report=QComboBox()
        self.report.setObjectName('fullScopeCheckReport')
        self.report.addItem(ui('Техническая матрица CHECK не выбрана'),None)
        for title,key in reports:
            self.report.addItem(title,key)
        self.report.setCurrentIndex(max(0,self.report.findData((prior or {}).get('model_report_id'))))
        area.addWidget(self.report,2,0,1,3)
        self.af488_check=(prior or {}).get('af488_check')
        history=QHBoxLayout()
        area.addLayout(history,3,0,1,3)
        button(ui('Архив допуска AF488…'),self.attach,history,'fullAttachAF488')
        button(ui('Убрать'),self.detach,history,'fullDetachAF488')
        self.history_note=QLabel()
        self.history_note.setWordWrap(True)
        history.addWidget(self.history_note,1)
        self.show_history()
        buttons=QDialogButtonBox(QDialogButtonBox.Ok|QDialogButtonBox.Cancel)
        area.addWidget(buttons,4,0,1,3)
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        self.primary=primary
        fit_available(self,890,590)

    def show_history(self):
        report=(self.af488_check or {}).get('report',{})
        self.history_note.setText(ui('Технический архив · ')+report['id'][:12] if report else ui('Архив не выбран.'))

    def attach(self):
        report,_=QFileDialog.getOpenFileName(self,ui('Закреплённый отчёт допуска AF488'),'','JSON (*.json)')
        if not report:
            return
        candidate,_=QFileDialog.getOpenFileName(self,ui('Кандидат из этого отчёта'),str(Path(report).parent),'JSON (*.json)')
        if not candidate:
            return
        from .analysis_contracts import verify_sealed
        from . import learning_af488 as AF
        try:
            checked=verify_sealed(read(Path(report)),AF.REPORT)
            frozen=AF.read_candidate(read(Path(candidate)))
            require(checked['candidate_id']==frozen['id'],'FULL_AF488_CHECK',ui('Отчёт и кандидат относятся к разным проверкам.'))
        except F.INPUT_ERRORS as error:
            self.history_note.setText(diagnostic(error))
            return
        self.af488_check=dict(report=checked,candidate=frozen)
        self.show_history()

    def detach(self):
        self.af488_check=None
        self.show_history()

    def value(self):
        projects,channels,metrics=[[b.item(i).data(Qt.UserRole) for i in range(b.count()) if b.item(i).checkState()==Qt.Checked]
                                   for b in self.boxes]
        require(projects and channels and metrics and set(self.primary.split('/'))<=set(channels),
                'FULL_SCOPE',ui('Укажите животных, показатели и каналы основного показателя.'))
        value=dict(projects=projects,metrics=metrics,model_report_id=self.report.currentData())
        if self.af488_check and TARGETS[0] in channels:
            value['af488_check']=self.af488_check
        return value,channels


class FullControls:
    def __init__(self,owner,setup,toolbar):
        self.owner=owner
        self.selection=None
        self.targets=list(TARGETS)
        self.result=None
        self.request=None
        self.reports=[]
        self.runs=[]
        bar=QHBoxLayout()
        setup.insertLayout(1,bar)
        self.scope=button(ui('Животные, каналы, показатели…'),self.select,bar,'fullScope')
        self.scope_note=QLabel()
        self.scope_note.setWordWrap(True)
        bar.addWidget(self.scope_note,1)
        self.preflight=button(ui('Проверить входы…'),self.preview,toolbar,'fullPreview')
        self.page=QWidget()
        owner.tabs.addTab(self.page,ui('Готовность полных данных'))
        layout=QVBoxLayout(self.page)
        self.note=QLabel(ui('Предпросмотр показывает поля, покрытия, закреплённые публикации и отложенные заявки.'))
        self.note.setWordWrap(True)
        layout.addWidget(self.note)
        self.projects,self.project_model=view('fullProjects',(ui('Животное'),ui('Ожидается'),ui('Поколение'),'P10','QC',ui('Доступность')),
            (170,90,135,110,90),self.page)
        layout.addWidget(self.projects,1)
        tabs=QTabWidget()
        layout.addWidget(tabs,2)
        self.fields,self.field_model=view('fullFields',
            (ui('Поле'),ui('Канал'),ui('CORE, мкм³'),ui('RAW, мкм³'),'QC',ui('Результат'),ui('Поканальный допуск')),
            (153,80,110,110,85,116),tabs)
        self.panels,self.panel_model=view('fullSourcePanels',('ID',ui('Панель Analysis'),ui('Единица'),ui('Строки'),ui('Результат')),
            (158,300,89,75),tabs)
        self.pending,self.pending_model=view('fullPending',(ui('Поле'),ui('Канал'),ui('Этап'),ui('Действие'),ui('Входные байты'),ui('Причина')),
            (145,75,80,215,108),tabs)
        self.variants,self.variant_model=view('fullVariants',(ui('Вариант'),ui('Состояние'),ui('Причина')),(255,125),tabs)
        self.checks,self.check_model=view('fullModelChecks',
            (ui('Участник'),'CHECK',ui('Канал'),ui('Версия / SHA'),ui('Режим'),'AP50','AP75',ui('Статус'),ui('История')),
            (123,92,65,207,91,68,68,100),tabs)
        for widget,title in ((self.fields,ui('Поля и опоры')),(self.panels,ui('Исходный Analysis')),(self.pending,ui('Отложенные входы')),
                             (self.variants,ui('Варианты сравнения')),(self.checks,ui('Наблюдаемые рамки CHECK'))):
            tabs.addTab(widget,title)
        row=QHBoxLayout()
        layout.addLayout(row)
        self.source=button(ui('Открыть исходный Analysis…'),self.open_source,row,'fullSourceReport')
        self.remeasure=button(ui('Пересчитать из сохранённых масок…'),self.open_analysis,row,'fullRemeasure')
        self.local_apply=button(ui('Локально обработать недостающие поля…'),self.open_local,row,'fullApplyMissingLocal')
        self.save=button(ui('Сохранить опись входов…'),self.save_pending,row,'fullSavePending')
        self.history=button(ui('Локальные расчёты…'),self.open_runs,row,'fullOpenRuns')
        self.source.setEnabled(False)
        self.remeasure.setEnabled(False)
        self.local_apply.setEnabled(False)
        self.save.setEnabled(False)
        self.projects.selectionModel().currentChanged.connect(self.draw_project)
        self.update_scope()

    def update_scope(self):
        value=self.selection
        self.scope_note.setText(ui('По умолчанию · действующие животные, три канала, все 45 мер') if value is None else
                                ui('{0} животных · {1} каналов · {2} мер', (len(value['projects'])), (len(self.targets)), (len(value['metrics']))))

    def clear(self):
        self.result=None
        self.request=None
        for model in (self.project_model,self.field_model,self.panel_model,self.pending_model,self.variant_model,self.check_model):
            model.replace([])
        self.source.setEnabled(False)
        self.remeasure.setEnabled(False)
        self.local_apply.setEnabled(False)
        self.save.setEnabled(False)

    def select(self):
        q=self.owner
        if q.base is None:
            return
        value=q.environment.currentData()
        members={p:m for p,m in C.members(q.base,q.state).items() if m['environment']==value and not m['archived']}
        def accepted(reports):
            dialog=Scope(q,members,self.selection,self.targets,q.target.currentData(),reports)
            if dialog.exec()==QDialog.Accepted:
                try:
                    self.selection,self.targets=dialog.value()
                except Exception as error:
                    q.status.setText(diagnostic(error))
                    return
                self.update_scope()
                q.invalidate()
        from .experiment_read_process import execute
        q.run(lambda boundary,progress:execute('FULL_MODEL_REPORTS',q.root,boundary=boundary,progress=progress,
                                              environment=value),accepted)

    def extend_request(self,result,eligible):
        q=self.owner
        selection=self.selection or dict(projects=sorted(eligible),metrics=list(R.METRICS),model_report_id=None)
        result['full']=dict(selection)
        result['full']['projects']=sorted(p for p in selection['projects'] if p in eligible)
        result['targets']=self.targets[:]
        if q.primary_only.isChecked():
            result['full']['metrics']=[result['query']['metric']]
        result['bindings']={p:v for p,v in result['bindings'].items() if p in result['full']['projects']}
        result.setdefault('evidence',dict(title=ui('Сравнение полных датасетов')))
        return result

    def preview(self):
        q=self.owner
        if q.task or q.base is None or q.foreign_archive:
            return
        try:
            request=q.value()
        except Exception as error:
            q.status.setText(diagnostic(error))
            return
        def done(value):
            if revision!=q.input_revision:
                return
            self.request=request
            self.show(value)
            q.tabs.setCurrentWidget(self.page)
            q.status.setText(ui('Входы проверены. Список доступных действий открыт в готовности полных данных.'))
        from .experiment_read_process import execute
        revision=q.input_revision
        q.run(lambda boundary,progress:execute('FULL_PREVIEW',q.root,request=request,boundary=boundary,progress=progress),done)

    def show(self,value):
        from .experiment_full_report import project_rows
        self.result=value
        local=sum(r.get('execution')=='LOCAL_APPLICATION_AVAILABLE' for r in value.get('pending',[]))
        self.note.setText(ui('Полные датасеты · ')+str(len(value['projects'] if 'projects' in value else value['subjects']))+
            ui(' животных · {0} пар «поле × канал» доступны для сверки и локального применения.', (local)))
        self.people=list(project_rows(dict(subjects=value.get('projects',value.get('subjects'))),{}))
        self.project_model.replace([(p['label']+' · '+passport(p['factors']),p['expected_fields'],p['generation'],p['guard_id'],
                                     'Подтверждён' if p['qc_confirmed'] else 'Ожидается подтверждение',
                                     p['reason'] or p['states']) for p in self.people])
        self.variant_model.replace([(r['title'],r['state'],r['reason']) for r in value.get('variants',[])])
        models=value.get('technical_models')
        if models:
            from .experiment_transfer_results import flat
            rows=[flat(r) for r in models['rows']]
        else:
            rows=[]
        values=[(r['biological_unit_id'],r['scene_id'],r['target'],
                                   ui('{0} · {1}', (r['model_id']), (r['weights_sha256'])),r['mode']+' / '+r['level'],
                                   r['AP50'],r['AP75'],r['reason'] or r['state'],r['check_look']) for r in rows]
        if history:=value.get('historical_check'):
            names={p['project_id']:p['label'] for p in self.people}
            values.extend((names[r['project_id']],r['scene_id'],'AF488',history['weights_sha256'],ui('Архив 3D'),
                           r['ap50'],r['ap75'],history['state'],join_text(', ', (history['reasons']))) for r in history['rows'])
        self.check_model.replace(values)
        self.save.setEnabled(value.get('schema')==F.INVENTORY and bool(value['pending']))
        self.local_apply.setEnabled(value.get('schema')==F.INVENTORY and local>0 and not self.owner.foreign_archive
                                    and not (self.owner.base or {}).get('_portable'))
        self.projects.selectRow(0)
        self.draw_project()

    def draw_project(self,*_):
        index=self.projects.currentIndex().row()
        selection=self.result is not None and 0<=index<len(self.people)
        p=self.people[index] if selection else {}
        self.source.setEnabled(bool(p.get('publication')))
        self.remeasure.setEnabled(bool(p) and not self.owner.foreign_archive
                                  and not (self.owner.base or {}).get('_portable'))
        self.field_model.replace([(f['scene_id'],CHANNELS[f['target']],f['core_um3'],f['raw_um3'],f['in_qc'],
                                   f['reason'] or f['state'],f['operator_reason'] or f['common_check'])
                                  for f in p.get('fields',[])])
        self.panel_model.replace([(r['panel'],r['title'],r['unit'],r['rows'],r['reason'] or r['state'])
                                 for r in p.get('panels',[])])
        self.pending_model.replace([(r['scene_id'],CHANNELS.get(r['target'],r['target']),r['stage'],
                                    input_action(r),r['bytes_hint'],r['reason'])
                                    for r in (self.result or {}).get('pending',[]) if r['project_id']==p.get('project_id')])

    def save_pending(self):
        path,_=QFileDialog.getSaveFileName(self.page,ui('Опись отложенных входов'),'full-dataset-pending.json','JSON (*.json)')
        if path and self.result.get('schema')==F.INVENTORY:
            atomic_json(Path(path),F.pending_manifest(self.result))
            self.owner.status.setText(ui('Сохранена адресная опись · ')+path)

    def start(self):
        q=self.owner
        if not self.request or not self.result or self.result.get('schema')!=F.INVENTORY:
            self.preview()
            return
        value=self.request
        preview_id=self.result['id']
        from .experiment_read_process import execute
        def run(boundary,progress):
            info=execute('FULL_PREPARE',q.root,request=value,preview_id=preview_id,boundary=boundary,progress=progress)
            return execute('FULL_RUN',q.root,run_id=info['id'],boundary=boundary,progress=progress)
        self.compute(run)

    def compute(self,work):
        q=self.owner
        revision=q.input_revision
        def done(result):
            if revision!=q.input_revision:
                q.status.setText(ui('Условия изменились. Результат сохранён в локальной истории.'))
                return
            q.display_result(result,frozen=False)
            q.status.setText(ui('Локальный расчёт завершён. Закрепите числа для выпуска отчёта.'))
            q.tabs.setCurrentIndex(2)
        q.run(work,done)

    def open_runs(self):
        q=self.owner
        from .experiment_read_process import execute
        def ready(items):
            dialog=QDialog(self.page)
            dialog.setWindowTitle(ui('Сохранённые локальные расчёты'))
            layout=QVBoxLayout(dialog)
            choices=QComboBox()
            choices.setObjectName('fullRunChoice')
            layout.addWidget(choices)
            for item in items:
                label=ui('{0} · {1}/{2} · {3}', (item['label']), (item['done']), (item['total']), (item['id'][:10]))
                state=ui('Готово') if item['complete'] else ui('Сохранено продолжение') if item['resumable'] else ui('Другая редакция')
                choices.addItem(state+' · '+label,item if item['resumable'] else None)
            b=QPushButton(ui('Продолжить / открыть'))
            b.setObjectName('fullRunResume')
            b.clicked.connect(dialog.accept)
            layout.addWidget(b)
            choices.currentIndexChanged.connect(lambda:b.setEnabled(bool(choices.currentData())))
            b.setEnabled(bool(choices.currentData()))
            fit_available(dialog,590,155)
            if dialog.exec()==QDialog.Accepted and (item:=choices.currentData()):
                self.compute(lambda boundary,progress:execute('FULL_RUN',q.root,run_id=item['id'],boundary=boundary,progress=progress))
        q.run(lambda boundary,progress:execute('FULL_RUNS',q.root,boundary=boundary,progress=progress),ready)

    def open_analysis(self):
        q=self.owner
        i=self.projects.currentIndex().row()
        if self.result is None or not 0<=i<len(self.people):
            return
        from .project_analysis_ui import ProjectAnalysisDialog
        from .learning_ui import keep_dialog
        window=keep_dialog(q.field_windows,ProjectAnalysisDialog(q.root,self.people[i]['project_id'],q))
        window.summaryBound.connect(self.summary_bound)
        window.show()

    def open_local(self):
        q=self.owner
        if q.task or q.foreign_archive or not self.request or not self.result or not self.local_apply.isEnabled():
            return
        from .experiment_local_application_ui import LocalDatasetDialog
        from .experiment_read_process import execute
        from .learning_ui import keep_dialog

        request,preview_id,revision=self.request,self.result['id'],q.input_revision
        def show(value):
            if revision!=q.input_revision:
                return
            window=keep_dialog(q.field_windows,LocalDatasetDialog(q.root,q.base,q,addressed_preview=value))
            window.summaryBound.connect(self.summary_bound)
            window.show()
        q.run(lambda boundary,progress:execute('FULL_LOCAL_APPLICATION_PREVIEW',q.root,request=request,
            preview_id=preview_id,boundary=boundary,progress=progress),show)

    def summary_bound(self):
        q=self.owner
        q.registryChanged.emit()
        if not q.foreign_archive:
            q.tabs.setCurrentIndex(1)
            q.status.setText(ui('Сводка закреплена. Выберите новую редакцию на вкладке «Сводки и изменения».'))

    def open_source(self):
        index=self.projects.currentIndex().row()
        if self.result is None or not 0<=index<len(self.people):
            return
        q=self.owner
        selection=self.people[index]
        def verify(*_):
            from .experiment_read_process import local_hint
            from .analysis_dataset_report import read_publication as open_dataset
            from .analysis_scenario_report import read_publication as open_scenarios

            _,state=C.inspection_context(q.root)
            refs=state['bindings'].get(selection['project_id'],[])
            binding=next((r for r in refs if r['id']==selection['binding_id']),None)
            published=next((d for d in (binding or {}).get('presentations',[])
                            if d['id']==selection['publication']['id']),None)
            require(published,'WAIT_ORIGINAL_PROJECT_REPORT',ui('Подключите исходную публикацию этой редакции.'))
            path=local_hint(published['locator'])
            manifest=read(path/'publication.json')
            require(file_hash(path/'publication.json')==published['manifest']['sha256']
                    and file_hash(path/'commit.json')==published['commit']['sha256'],
                    'FULL_PROJECT_REPORT',ui('Исходная публикация была изменена.'))
            value=(open_scenarios if manifest.get('run_id') else open_dataset)(path)
            require(value['id']==published['id'],'FULL_PROJECT_REPORT',ui('Публикация другой редакции.'))
            return path/value['HTML']
        q.run(verify,lambda file:QDesktopServices.openUrl(QUrl.fromLocalFile(str(file))))
