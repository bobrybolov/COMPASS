"""Open precisely the F08 project report belonging to the active dataset summary."""
from PySide6.QtCore import QUrl,Qt
from PySide6.QtGui import QDesktopServices

from .adaptive_ui import Task
from .analysis_contracts import require
from .article_release_viewer import choose_edition
from .ui_language import application_language
from .ui_text import diagnostic,ui


def match_project(snapshot, dataset):
    matches=[animal for animal,r in snapshot['projects'].items() if
             (r['numeric_id'],r['source_project_id'],r['generation'],r['cohort_id'])==
             (dataset['id'],dataset['project_id'],dataset['generation_id'],dataset['cohort_id'])]
    require(len(matches)==1,'ARTICLE_RELEASE_LEGACY_PARENT',ui('Выберите выпуск с этой редакцией сводки.'))
    return matches[0]


def choose(owner):
    if owner.root is None or owner.report_task:
        return
    edition=choose_edition(owner)
    if edition is None:
        return
    root=owner.root
    def checked():
        from . import article_release as A
        from .analysis_dataset import read_snapshot
        from .article_release_worker import run
        _,doc=run(dict(operation='open',folder=str(edition)),lambda:None,lambda *_:None)
        numeric=A.open_numeric(edition.parent/doc['snapshot'],verify=False)
        _,dataset=read_snapshot(root,verify=False)
        return match_project(numeric,dataset),doc
    task=Task(checked,owner)
    owner.report_task=task
    owner.poll()
    def display(result):
        if owner.root!=root:
            return
        animal,doc=result
        lang=application_language().language
        report=next(r for r in doc['reports'] if r['scope']==animal and r['language']==lang)
        from .article_release_viewer import open_document
        url=QUrl.fromLocalFile(str(edition/report['html']))
        view=open_document(owner,url,'html',animal)
        if view is None:
            QDesktopServices.openUrl(url)
        else:
            owner.page.dialogs.append(view)
    def failed(error):
        if owner.root==root:
            owner.error.setText(diagnostic(error))
    def finished():
        owner.report_task=None
        task.deleteLater()
        owner.poll()
    task.done.connect(display,Qt.QueuedConnection)
    task.failed.connect(failed,Qt.QueuedConnection)
    task.finished.connect(finished,Qt.QueuedConnection)
    task.start()
