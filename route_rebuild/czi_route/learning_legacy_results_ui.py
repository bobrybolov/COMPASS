"""Preserve historical weight/recipe identity when opening downstream CHECK.

A historical executor is not silently converted into a D04 training run.
Catalog operators can evaluate its exact weights; when a compatible D04 run
exists it can also host a new explicit L05 comparison.
"""
from pathlib import Path
from PySide6.QtWidgets import QVBoxLayout,QHBoxLayout
from .qt_text import QDialog,QLabel,QComboBox,QTableWidget,QPlainTextEdit
from .ui_text import ui,diagnostic
from .learning_gui_support import language_bar,PageRows,label
from .learning_ui import NAMES,button,keep_dialog
from .adaptive_ui import Task
from .remote_contracts import read_json,RemoteError
from .core import RouteError
from . import experiment_manager as E


def compatible_runs(root,intent,models):
    v=E.read(root)
    rows=[]
    for record in v['runs'].values():
        path=Path(record['path'])
        if record['route']!=intent['route'] or record['mode']=='APPLICATION' or not (path/'plan.json').is_file():continue
        try:
            from .learning_run import plan
            p=plan(path)
            if (not p.get('schema','').startswith('compass.experiment-learning') or not p['schema'].endswith('/2')
                or p.get('experiment_id')!=v['experiment_id'] or p.get('data_environment')!=intent['request']['environment']
                or p.get('model_engine')!=intent['request']['model_engine']):continue
            registered=read_json(path/'registered-models.json') if (path/'registered-models.json').is_file() else {}
            covered={t:[mid] for t,mid in models.items() if t in registered and mid in v['models']}
            if covered:rows.append((record['run_id'],str(path),covered))
        except (OSError,ValueError,KeyError,TypeError,RemoteError,RouteError):continue
    return v,sorted(rows)


class LegacyResults(QDialog):
    def __init__(self,experiment,root,intent,terminal,parent=None):
        super().__init__(parent)
        self.experiment=Path(experiment);self.root=Path(root);self.intent=intent;self.terminal=terminal
        self.models={t:r['model_id'] for t,r in terminal['targets'].items() if r.get('model_id') and r['state']=='FINAL_MODEL_READY'}
        self.task=None;self.value=None;self.views=[];self.rows=[]
        self.setWindowTitle(ui('Сохранённые модели прежнего рецепта'));self.resize(1000,600)
        layout=QVBoxLayout(self);self.language_selector=language_bar(self,layout)
        info=QLabel(ui('Исходный запуск и его веса остаются в прежнем рецепте. Независимый CHECK выполняется через поканальные операторы либо в совместимом многопроектном запуске. Смена процедуры не переобучает веса.'))
        info.setWordWrap(True);layout.addWidget(info)
        self.table=QTableWidget(0,6);self.table.setHorizontalHeaderLabels([ui('Канал'),ui('Состояние'),ui('Эпохи'),ui('Updates'),'Model ID','SHA-256'])
        layout.addWidget(self.table);self.pager=PageRows(self.table,layout,key=lambda pair:pair[0],cells=self.cells)
        self.pager.set(list(terminal['targets'].items()))
        self.selector=QComboBox();layout.addWidget(QLabel(ui('Совместимый запуск для сравнения CHECK')));layout.addWidget(self.selector)
        row=QHBoxLayout();layout.addLayout(row)
        self.compare=button(ui('Открыть многопроектный CHECK…'),self.open_compare,row);self.compare.setEnabled(False)
        self.catalog=button(ui('Открыть точную модель в каталоге…'),self.open_catalog,row);self.catalog.setEnabled(False)
        self.report_button=button(ui('Отчёт выбранного канала…'),self.open_report,row)
        button(ui('Закрыть'),self.reject,row)
        self.note=QLabel(ui('Чтение состояния…'));self.note.setWordWrap(True);layout.addWidget(self.note)
        self.task=Task(lambda:compatible_runs(self.experiment,self.intent,self.models),self)
        self.task.done.connect(self.loaded);self.task.failed.connect(lambda e:self.note.setText(diagnostic(e)))
        self.task.finished.connect(self._task_finished);self.task.start()

    def cells(self,pair):
        t,r=pair;dose=r.get('dose') or {}
        return (NAMES[t],label(r['state']),r.get('epochs'),dose.get('final'),r.get('model_id'),(r.get('weights') or {}).get('sha256'))

    def loaded(self,result):
        self.value,self.rows=result
        for key,path,covered in self.rows:self.selector.addItem(key[:12]+' · '+', '.join(NAMES[t].split(' · ')[0] for t in covered),(path,covered))
        self.compare.setEnabled(bool(self.rows))
        self.catalog.setEnabled(bool(self.models))
        if not self.models:
            self.note.setText(ui('Сохранён результат исторического исполнителя без зарегистрированной совместимой модели. Доступны отчёт и точная доза; CHECK другого исполнителя не запускается.'))
            return
        self.note.setText(ui('Выберите совместимый запуск и подтвердите полный состав CHECK.') if self.rows else
            ui('Нет совместимого многопроектного запуска CHECK. В каталоге откройте точную модель и подготовьте поканальный оператор. Прежний результат остаётся доступен.'))

    def _task_finished(self):
        task=self.task;self.task=None;task.deleteLater();self.compare.setEnabled(bool(self.rows))

    def open_report(self):
        if self.task:return
        record=self.pager.record() or next(iter(self.terminal['targets'].items()),None)
        if not record or not record[1].get('report'):return
        ref=record[1]['report']
        from .core import file_hash
        from .remote_contracts import require,relative
        def read():
            path=self.root/relative(ref['file'])
            require(path.is_file() and path.stat().st_size==ref['bytes'] and file_hash(path)==ref['sha256'],
                'LEARNING_ROUTE_TERMINAL','Нет подтверждённого завершения обучения.')
            report=read_json(path)
            return report,ref['sha256']
        def show(value):
            report,sha=value;selection=report.get('selection',{})
            d=QDialog(self);d.setWindowTitle(ui('Отчёт выбранного канала…'));d.resize(720,500)
            layout=QVBoxLayout(d);language_bar(d,layout);detail=QPlainTextEdit();detail.setReadOnly(True)
            row=record[1];dose=row.get('dose') or {}
            from .ui_text import join_text
            detail.setPlainText(join_text('\n',[NAMES[record[0]],label(row['state']),
                ui('Эпохи / updates: {0} / {1}',row.get('epochs') if row.get('epochs') is not None else '—',dose.get('final','—')),
                ui('Наблюдаемые обновления поиска: ')+str(dose.get('search','—')),
                'SHA-256 '+sha,'Selection: '+str(selection.get('state') or selection.get('selected_epochs') or '—'),
                ui('CHECK не используется при обучении.'),str(self.root/ref['file'])]))
            layout.addWidget(detail);button(ui('Закрыть'),d.reject,layout);keep_dialog(self.views,d).show()
        self.task=Task(read,self);self.task.done.connect(show);self.task.failed.connect(lambda e:self.note.setText(diagnostic(e)));self.task.finished.connect(self._task_finished);self.task.start()

    def open_compare(self):
        if self.task or not self.selector.currentData():return
        from .learning_evaluation_ui import Dialog
        path,extra=self.selector.currentData()
        from .learning_workflow import read_check
        from .learning_run import plan
        def done(result):
            d=keep_dialog(self.views,Dialog(path,self.experiment,self,snapshot=self.value,preferred_extras=extra,prepared=result));d.show()
        self.task=Task(lambda:(plan(path),read_check(path)),self);self.compare.setEnabled(False)
        self.task.done.connect(done);self.task.failed.connect(lambda e:self.note.setText(diagnostic(e)))
        self.task.finished.connect(self._task_finished);self.task.start()

    def open_catalog(self):
        from .learning_catalog_versions_ui import Catalog
        row=self.pager.record();mid=row[1].get('model_id') if row else next(iter(self.models.values()),None)
        if mid:
            d=keep_dialog(self.views,Catalog(self.experiment,self));d.preferred_model=mid;d.show()

    def busy(self):return self.task is not None or any(getattr(d,'busy',lambda:False)() for d in self.views)
    def reject(self):
        if not self.busy():super().reject()
    def closeEvent(self,event):
        if self.busy():event.ignore()
        else:super().closeEvent(event)
