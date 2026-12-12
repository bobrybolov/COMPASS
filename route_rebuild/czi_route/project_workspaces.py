"""Project-bound Qt workspaces: navigation never retargets a live callback."""
from __future__ import annotations

from .ui_text import ui, diagnostic
import json
from pathlib import Path
import sqlite3


from PySide6.QtCore import QCoreApplication, QObject,QTimer,QThread,QSettings,Qt
from PySide6.QtWidgets import QApplication
from .qt_text import QLabel, QMessageBox

from .core import RouteError
from .operation_context import ScientificCache


class Navigation:
    def __init__(self,project_id):self.id=project_id;self.settings=QSettings('COMPASS','navigation-v1')
    def get(self,key,default=None):return self.settings.value('projects/'+self.id+'/'+key,default)
    def set(self,key,value):self.settings.setValue('projects/'+self.id+'/'+key,value)


class Workspaces(QObject):
    @classmethod
    def application(cls):
        app=QApplication.instance()
        if not hasattr(app,'_compass_workspaces'):app._compass_workspaces=cls(app)
        return app._compass_workspaces

    def __init__(self,parent):
        super().__init__(parent);self.windows={};self.current=None;self.manager=None;self.experiment=None;self.project_bindings={}
        self.cache=ScientificCache();self._collecting=False;self.registry=None;self._seen_window=False;self._pending_window=None
        parent.setQuitOnLastWindowClosed(False);parent.lastWindowClosed.connect(self.maybe_quit)
        self.timer=QTimer(self);self.timer.timeout.connect(self.collect);self.timer.start(1000)

    def register(self,window):
        for path,registered in list(self.windows.items()):
            if registered is window:self.windows.pop(path)
        if window.project:
            self.windows[str(window.project.directory)]=window
            window.setProperty('compass_project_id',window.project.meta('id'))
            window.experiment_root,window.experiment_registry=self.project_bindings.get(
                str(window.project.directory),(None,None))
            self.bind_window(window)
        elif window.remote_archive_path:self.windows[str(window.remote_archive_path.resolve())]=window
        self.current=window;self._seen_window=True

    def confirm_leave(self,window):
        editor=window.editor
        pending=bool(window.canvas._contour or window.canvas._stroke)
        dirty=bool(getattr(editor,'dirty',False) or pending or getattr(window,'_annotation_unsaved',False))
        if dirty:
            box=QMessageBox(window);box.setWindowTitle(ui('Сохранить разметку исходного проекта?'))
            box.setText(ui('Изменения принадлежат ')+window.project.meta('title')+ui('. Сохраните их перед переходом.'))
            save=box.addButton(ui('Сохранить и перейти'),QMessageBox.AcceptRole)
            stay=box.addButton(ui('Остаться'),QMessageBox.RejectRole);box.setDefaultButton(stay);box.exec()
            if box.clickedButton() is not save:return False
            if pending:
                if editor is None:raise RouteError('ANNOTATION_NOT_READY',ui('Откройте задание и завершите контур перед переходом.'))
                if window.canvas.tool not in ('contour','outline','brush','erase','known','unknown'):
                    raise RouteError('ANNOTATION_ACTION_PENDING',ui('Завершите или отмените текущее действие перед переходом.'))
                if window.canvas._contour or window.canvas.tool=='outline':
                    from .annotation import polygon_mask
                    polygon_mask(window.canvas._contour or window.canvas._stroke,(512,512))
                window.canvas.finish_contour()
        if editor:editor.save();window._annotation_unsaved=False
        return True

    def activate(self,source,path,title=None):
        path=Path(path).expanduser().resolve()
        if title is None and not (path/'project.sqlite3').is_file():
            raise RouteError('PROJECT_NOT_FOUND',ui('Каталог проекта недоступен. Сверьте расположение; закрытые сводки открывайте из менеджера эксперимента.'))
        if source is not None and path==(source.project.directory if source.project else source.remote_archive_path):self.current=source;source.show();source.raise_();source.activateWindow();return source
        if source is not None and source.project and not self.confirm_leave(source):
            self.update_contexts();return None
        target=self.windows.get(str(path))
        created=target is None
        if target is None:
            if title and not (path/'project.sqlite3').exists():
                from .project import Project
                with Project(path,title):pass
            from .gui import RouteWindow
            target=RouteWindow(path,workspace_router=self)
            target.setAttribute(Qt.WA_DeleteOnClose,True)
        self.current=target
        deferred=created and source is not None
        if deferred:self._pending_window=target
        # Preserve the synchronous ownership handoff: an idle source releases its
        # writer before activate() returns, even though native painting is next.
        if source is not None and source is not target and source in self.windows.values():
            source.hide()
            self.close_viewers(source)
            if not self.busy(source):source.close()
        def present():
            # A later navigation/close may supersede this constructed window.
            if self._pending_window is target:self._pending_window=None
            if self.current is not target or target not in self.windows.values():return
            target.show();target.raise_();target.activateWindow()
            self.update_contexts()
        if deferred:
            # Give pending input/progress/timers a turn between constructing the
            # pages and the first native layout/paint. No nested event loop and
            # no retargeting of project-owned callbacks.
            QTimer.singleShot(1,present)
        else:present()
        return target

    def activate_safe(self,source,path,title=None):
        try:return self.activate(source,path,title)
        except Exception as error:
            if source:source.show_error(error)
            elif self.manager:self.manager.status.setText(ui('Проект не открыт: ')+diagnostic(error))
            return None

    def close_viewers(self,window):
        # Run/receiver dialogs retain immutable owner/root and may keep working.
        # Plain image viewers must release their arrays when left behind.
        for child in list(window.findChildren(__import__('PySide6.QtWidgets',fromlist=['QDialog']).QDialog)):
            if child.__class__.__module__.endswith(('learning_viewer','analysis_viewer')) or child.__class__.__name__ in ('XYViewer','VolumeViewer'):
                child.setAttribute(Qt.WA_DeleteOnClose,True);child.close()

    def busy(self,window):
        if window.worker is not None:return True
        if any(t.isRunning() for t in window.findChildren(QThread)):return True
        remote=getattr(window,'remote_dialogs',[])
        if any(not getattr(d,'closing',False) for d in remote):return True
        for page in (getattr(window,'analysis_page',None),getattr(window,'generalization_page',None)):
            busy=getattr(page,'busy',False)
            try:
                if busy() if callable(busy) else busy:return True
            except RuntimeError:pass
        return False

    def collect(self):
        if self._collecting:return
        self._collecting=True
        try:
            for path,window in list(self.windows.items()):
                try:
                    if window.project is None and not window.remote_archive_path:self.windows.pop(path,None)
                    elif window is not self.current and not window.isVisible() and not self.busy(window):window.close()
                except RuntimeError:self.windows.pop(path,None)
        finally:self._collecting=False
        self.maybe_quit()

    def maybe_quit(self):
        if not self._seen_window:return
        if self._pending_window is self.current and self.current in self.windows.values():return
        visible=any(w.isVisible() for w in QApplication.topLevelWidgets())
        if visible:return
        remaining=[w for w in self.windows.values() if w.project is not None or w.remote_archive_path]
        if remaining:
            # Closing P2 must not let Qt terminate a hidden P1 worker/receiver.
            target=next((w for w in remaining if self.busy(w)),remaining[0])
            self.current=target;target.show();target.raise_()
            target.status.setText(ui('В этом проекте сохранена незавершённая работа. Управление относится только к указанному запуску.'))
        else:QApplication.instance().quit()

    def project_rows(self):
        if self.registry:
            return [(p['title'],p['directory']) for p in self.registry['projects'].values() if not p['archived']]
        return [(w.project.meta('title'),p) for p,w in self.windows.items() if w.project]

    def update_contexts(self):
        rows=self.project_rows()
        for window in list(self.windows.values()):
            try:window.update_project_context(rows)
            except RuntimeError:pass

    def unregister(self,window):
        for path,w in list(self.windows.items()):
            if w is window:self.windows.pop(path,None)
        if self.current is window:self.current=None
        self.cache.clear()

    def manager_for(self,source,experiment=None):
        from .experiment_manager_ui import Manager
        if self.manager is None:
            self.manager=Manager(experiment=experiment,context_provider=lambda:self.current.remote_source_context() if self.current else None)
            self.manager.openProject.connect(lambda path:self.activate_safe(self.current,path))
            self.manager.rootChanged.connect(self.set_experiment)
            self.manager.registryChanged.connect(self.registry_changed)
            self.manager.openStage.connect(self.open_stage)
            self.manager.openTrainingTask.connect(self.open_training_task)
        elif experiment:self.manager.set_root(experiment)
        if self.manager.root:self.set_experiment(str(self.manager.root))
        self.manager.timer.start(1000)
        if self.manager.isMinimized():self.manager.showNormal()
        else:self.manager.show()
        self.manager.raise_();self.manager.activateWindow()
        return self.manager

    def set_experiment(self,path):
        changed=self.experiment!=Path(path).resolve();self.experiment=Path(path).resolve()
        if changed:self.registry=None
        self.update_contexts()

    def open_stage(self,path,stage):
        target=self.activate_safe(self.current,path)
        if target:
            pages={'CZI':0,'Q_H':1,'Z':2,'W':3,'TRAIN':6,'CHECK':6,'MODELS':7,'APPLICATION':8,'QC':9,'NUMERIC':9,'PUBLICATION':10,'BINDING':10}
            target.tabs.setCurrentIndex(pages.get(stage,0))

    def open_training_task(self,path,row):
        """Exact roster navigation; cold project setup yields between pages."""
        path=Path(path).resolve();source=self.current;experiment=self.experiment
        def notice(message):
            if self.manager:self.manager.status.setText(message)
        self._training_navigation=None
        if str(path) in self.windows:
            target=self.activate_safe(source,path)
            if target:target.guard(lambda:target.open_training_roster_task(row))
            return
        if not (path/'project.sqlite3').is_file():
            notice(ui('Каталог проекта недоступен. Сверьте расположение; закрытые сводки открывайте из менеджера эксперимента.'));return
        if source is not None and source.project and not self.confirm_leave(source):return
        from .gui import RouteWindow
        target=RouteWindow(path,workspace_router=self,staged=True)
        request=object();self._training_navigation=request
        notice(ui('Открывается проект выбранной задачи…'))
        def abandon():
            if getattr(self,'_training_navigation',None) is request:self._training_navigation=None
            target.abandon_setup()
        def advance():
            if getattr(self,'_training_navigation',None) is not request or self.current is not source or self.experiment!=experiment:
                abandon();return
            try:
                stage=target.advance_setup()
                if stage=='HANDOFF':
                    # The origin may have been edited while setup was yielding.
                    if source is not None and source.project and not self.confirm_leave(source):
                        abandon();return
                if stage!='READY':
                    QTimer.singleShot(2,advance);return
                self._training_navigation=None
                target.setAttribute(Qt.WA_DeleteOnClose,True)
                if source is not None and source is not target and source in self.windows.values():
                    source.hide();self.close_viewers(source)
                    if not self.busy(source):source.close()
                target.show();target.raise_();target.activateWindow()
                self.update_contexts()
                notice(ui('Открыт проект выбранной задачи.'))
                target.guard(lambda:target.open_training_roster_task(row))
            except Exception as error:
                if target in self.windows.values():
                    self._training_navigation=None;target.show();target.show_error(error)
                else:
                    abandon();notice(ui('Проект не открыт: ')+diagnostic(error))
        QTimer.singleShot(0,advance)

    def bind_window(self,window):
        if not window.project or not self.registry or not self.experiment:return
        from . import experiment_manager as M
        pid=M.canonical(self.registry,window.project.meta('id'));row=self.registry['projects'].get(pid)
        if not row or Path(row['directory']).resolve()!=window.project.directory:return
        if window.experiment_root is None or window.experiment_root==self.experiment:
            window.experiment_root=self.experiment;window.experiment_registry=self.registry
            self.project_bindings[str(window.project.directory)]=(self.experiment,self.registry)

    def registry_changed(self,value):
        self.registry=value
        for window in self.windows.values():self.bind_window(window)
        self.update_contexts()


def context_label(project,experiment=None,registry=None):
    if project is None:
        return QCoreApplication.translate("ProjectWorkspace", "Проект ещё не выбран")
    is_synthetic = (project.setting("data_kind") == "SYNTHETIC_DEMONSTRATION"
                    or project.meta("validation_scope") == "ENGINEERING_GUI_TEST")
    environment = "SYN" if is_synthetic else "REAL"
    title = QCoreApplication.translate("ProjectWorkspace", "Отдельный проект")
    biological = project.meta("specimen") or QCoreApplication.translate("ProjectWorkspace", "не указан")
    if experiment:
        from . import experiment_manager as M
        try:
            value=registry
            if value is None:raise KeyError('Registry loading')
            row=value['projects'][M.canonical(value,project.meta('id'))]
            title=value['title'];biological=row['biological_unit_id'];environment=row['environment']
        except Exception:
            title = QCoreApplication.translate("ProjectWorkspace", "Эксперимент: требуется сверка привязки")
    if environment in ("SYN", "SYNTHETIC"):
        environment = QCoreApplication.translate("ProjectWorkspace", "SYN · инженерные данные")
    return QCoreApplication.translate(
        "ProjectWorkspace", "{context} · {project} · биологический ID: {biological} · {environment}\nUUID: {uuid}"
    ).format(context=title, project=project.meta("title"), biological=biological,
             environment=environment, uuid=project.meta("id"))
