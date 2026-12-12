"""Qt handlers for the unified L02 wizard; SYN, no direct GUI dispatch."""
import time

from PySide6.QtWidgets import QApplication
from PySide6.QtCore import Qt
from czi_route import experiment_manager as E,learning_route as R
from czi_route.learning_route_ui import TrainingRouteWizard
from czi_route.core import TARGETS
from test_learning_route_catalog import member


def wait(app,dialog):
    until=time.monotonic()+45
    while dialog.busy() and time.monotonic()<until:
        app.processEvents();time.sleep(.01)
    app.processEvents()
    assert not dialog.busy()


def test_wizard_scope_missing_channel_freeze_and_restore(tmp_path):
    app=QApplication.instance() or QApplication([])
    exp=tmp_path/'experiment';E.create(exp,'SYN route UI',managed=True)
    a=member(exp,0);b=member(exp,1,TARGETS[:2])
    d=TrainingRouteWizard(exp,project_id=b)
    try:
        d.show();wait(app,d)
        assert d.current.currentData()==b
        assert d.preset.currentData()=='LOCAL_XY_ADAPTIVE'
        d.preset.setCurrentIndex(d.preset.findData('ALL_BASE_FIXED100'))
        assert d.scope.currentData()=='ALL_ACTIVE' and not d.scope.isEnabled()
        assert d.projects.rowCount()==2
        for row in range(2):
            assert d.projects.item(row,1).checkState()==Qt.Checked
            assert not d.projects.item(row,1).flags()&Qt.ItemIsUserCheckable
        d.preview_button.click();wait(app,d)
        assert d.current_preview is not None and not d.current_preview['ready']
        assert not d.freeze_button.isEnabled()
        d.channels[TARGETS[-1]].setChecked(False)
        d.preview_button.click();wait(app,d)
        assert d.current_preview['ready'] and d.freeze_button.isEnabled()
        assert d.current_preview['dose'][TARGETS[0]]['fixed_updates']==3600
        assert d.dose.item(0,3).text()=='36'
        assert d.dose.horizontalHeaderItem(3).text() in ('Обновлений / эпоху','Updates / epoch')
        assert d.projects.horizontalHeaderItem(2).text()=='AF488'
        from czi_route.ui_language import application_language
        language=application_language();previous=language.language;signature=d.current_preview['training_signature']
        try:
            language.request('en',persist=False);app.processEvents()
            assert d.dose.horizontalHeaderItem(3).text()=='Updates / epoch'
            assert d.current_preview['training_signature']==signature and d.freeze_button.isEnabled()
        finally:language.request(previous,persist=False);app.processEvents()
        d.freeze_button.click();wait(app,d)
        assert d.saved_result and not d.freeze_button.isEnabled()
        assert d.saved_result['intent']['project_ids']==sorted([a,b])
        assert len(E.read(exp)['runs'])==1
        saved=d.saved_result['intent']['operation_id']
        d.open_saved_button.click();wait(app,d)
        assert d.saved_result['intent']['operation_id']==saved
        assert d.check_revision_button.isEnabled()
        d.check_revision_button.click();wait(app,d)
        assert d.saved_result['evaluation']==d.saved_result['latest_evaluation']
        assert d.status.text().split(' · ')[0] in ('Редакция CHECK уже актуальна.','CHECK revision is already current.')
        assert d.caption.text().endswith(str(E.read(exp)['revision']))
        assert len(E.read(exp)['runs'])==1
        # A newer member is visible in the same all-active preset after
        # refresh. Existing plans remain frozen; selecting is not dispatch.
        c=member(exp,2,TARGETS[:2])
        d.refresh_button.click();wait(app,d)
        assert d.scope.currentData()=='ALL_ACTIVE' and d.projects.rowCount()==3
        assert d.preset.currentData()=='ALL_BASE_FIXED100' and not d.channels[TARGETS[-1]].isChecked()
        d.preview_button.click();wait(app,d)
        assert d.current_preview['ready'] and d.current_preview['dose'][TARGETS[0]]['fixed_updates']==5400
        d.preset.setCurrentIndex(d.preset.findData('LOCAL_XY_FIXED100'))
        assert d.recipe_key()==R.XY and d.scope.currentData()=='PROJECT'
        assert d.dose.rowCount()==0 and d.check_rows.rowCount()==0
        d.current.setCurrentIndex(d.current.findData(c))
        assert d.request()['application_projects']==[c]
        assert d.request()['check_projects']==[c]
        assert all(box.currentData() is None for box in d.parents.values())
        assert not d.freeze_button.isEnabled()
    finally:d.close();app.processEvents()
    reopened=TrainingRouteWizard(exp,project_id=a)
    try:
        reopened.show();wait(app,reopened)
        reopened.saved.setCurrentIndex(reopened.saved.findData(saved))
        reopened.open_saved_button.click();wait(app,reopened)
        assert reopened.saved_result['intent']['operation_id']==saved
    finally:reopened.close();app.processEvents()


def test_manager_and_project_training_actions_share_wizard(tmp_path):
    from czi_route.experiment_manager_ui import Manager
    from czi_route.gui import RouteWindow
    app=QApplication.instance() or QApplication([])
    exp=tmp_path/'experiment';E.create(exp,'SYN route entry',managed=True)
    a=member(exp,0);b=member(exp,1)
    manager=Manager(experiment=exp)
    wizard=manager.open_training_route(project_id=b)
    try:
        wait(app,wizard)
        assert wizard.current.currentData()==b
        assert wizard.objectName()=='trainingRouteWizard'
        assert manager.findChild(type(wizard.preview_button),'experimentTrainingRoute') is not None
    finally:
        wizard.close();manager.close();app.processEvents()
    from czi_route.project import Project
    from czi_route.remote_contracts import digest
    folder=E.read(exp)['projects'][a]['directory'];p=Project(folder)
    sample=p.get('sample','current')
    for item in sample['selected']:
        item.update(core_source_z=list(range(9)),source_sha256=digest(dict(scene=item['scene_key'],SYN=a)))
    sample.update(state='SELECTION_PLAN_READY',freeze_id=digest(sample))
    p.put('sample','current',sample);p.set_setting('data_kind','SYNTHETIC_DEMONSTRATION');p.close()
    window=RouteWindow(folder)
    try:
        # Same GUI action as the project page; bind a disposable manager
        # rather than use the user's saved experiment preference.
        active=Manager(experiment=exp)
        window.workspace_router.manager=active
        dlg=window.open_training_route()
        wait(app,dlg)
        assert dlg.current.currentData()==a and isinstance(dlg,TrainingRouteWizard)
        dlg.close();active.close()
    finally:window.close();app.processEvents()
