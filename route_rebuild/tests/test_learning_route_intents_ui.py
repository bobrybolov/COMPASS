"""Qt handlers for the unified L02 wizard; SYN, no direct GUI dispatch."""
import time

from PySide6.QtWidgets import QApplication
from PySide6.QtCore import Qt, QEvent, QThread
from czi_route import experiment_manager as E,learning_route as R
from czi_route.learning_route_ui import TrainingRouteWizard
from czi_route.core import TARGETS
from test_learning_route_catalog import member


def test_archived_xy_model_labels_follow_their_actual_protocol():
    from czi_route import xy_protocol
    from czi_route.learning_gui_support import label

    assert label(xy_protocol.ADAPTIVE) == label('ADAPTIVE')
    assert label(xy_protocol.FIXED) == label('FIXED_100')
    assert label(xy_protocol.ADAPTIVE) != label(xy_protocol.FIXED)
    assert label(None) == '—'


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
    finally:
        wait(app,d);d.close();d.deleteLater();app.sendPostedEvents(None,QEvent.DeferredDelete);app.processEvents()
    reopened=TrainingRouteWizard(exp,project_id=a)
    try:
        reopened.show();wait(app,reopened)
        reopened.saved.setCurrentIndex(reopened.saved.findData(saved))
        reopened.open_saved_button.click();wait(app,reopened)
        assert reopened.saved_result['intent']['operation_id']==saved
    finally:
        wait(app,reopened);reopened.close();reopened.deleteLater();app.sendPostedEvents(None,QEvent.DeferredDelete);app.processEvents()


def _flush_deletions(app):
    app.sendPostedEvents(None,QEvent.DeferredDelete)
    app.processEvents()


def _settle_manager(app,manager):
    """A manager close is asynchronous while its metadata worker is alive."""
    manager.timer.stop()
    end=time.monotonic()+45
    while any(x is not None for x in (manager.refresh_task,manager.task,manager.window_import)):
        assert time.monotonic()<end,'manager metadata did not finish'
        app.processEvents();time.sleep(.01)
    app.processEvents()
    assert not any(t.isRunning() for t in manager.findChildren(QThread))


def test_manager_and_project_training_actions_share_wizard(tmp_path):
    from czi_route.experiment_manager_ui import Manager
    from czi_route.gui import RouteWindow
    from czi_route.project_workspaces import Workspaces
    app=QApplication.instance() or QApplication([])
    exp=tmp_path/'experiment';E.create(exp,'SYN route entry',managed=True)
    a=member(exp,0);b=member(exp,1)
    manager=Manager(experiment=exp);manager.show();_settle_manager(app,manager)
    wizard=manager.open_training_route(project_id=b)
    try:
        wait(app,wizard)
        assert wizard.current.currentData()==b
        assert wizard.objectName()=='trainingRouteWizard'
        assert manager.findChild(type(wizard.preview_button),'experimentTrainingRoute') is not None
    finally:
        wait(app,wizard);wizard.close();_flush_deletions(app)
        _settle_manager(app,manager);assert manager.close();manager.deleteLater();_flush_deletions(app)
    from czi_route.project import Project
    from czi_route.remote_contracts import digest
    folder=E.read(exp)['projects'][a]['directory'];p=Project(folder)
    sample=p.get('sample','current')
    for item in sample['selected']:
        item.update(core_source_z=list(range(9)),source_sha256=digest(dict(scene=item['scene_key'],SYN=a)))
    sample.update(state='SELECTION_PLAN_READY',freeze_id=digest(sample))
    p.put('sample','current',sample);p.set_setting('data_kind','SYNTHETIC_DEMONSTRATION');p.close()
    # Own a separate router. Overwriting the application-wide router's manager
    # can orphan its earlier metadata QThread in a full-suite process.
    previous_quit=app.quitOnLastWindowClosed()
    router=Workspaces(app);router.timer.stop()
    window=RouteWindow(folder,workspace_router=router);window.show()
    active=Manager(experiment=exp);router.manager=active
    dlg=None
    try:
        dlg=window.open_training_route()
        wait(app,dlg);_settle_manager(app,active)
        assert dlg.current.currentData()==a and isinstance(dlg,TrainingRouteWizard)
    finally:
        if dlg is not None:
            wait(app,dlg);dlg.close();_flush_deletions(app)
        _settle_manager(app,active)
        # RouteWindow also defers closure while a preview/worker is active.
        window.close();end=time.monotonic()+45
        while window.project is not None:
            assert time.monotonic()<end,'project window did not close'
            app.processEvents();time.sleep(.01)
        assert not any(t.isRunning() for t in window.findChildren(QThread))
        window.deleteLater();_flush_deletions(app)
        assert active.close();active.deleteLater();router.manager=None
        router.timer.stop();router.deleteLater();_flush_deletions(app)
        app.setQuitOnLastWindowClosed(previous_quit)


def test_isolated_wizard_reads_same_roster_and_rejects_stale_request(tmp_path):
    import pytest
    from czi_route import experiment_metadata as reader
    from czi_route.core import RouteError
    exp=tmp_path/'experiment'
    E.create(exp,'SYN reader',managed=True)
    member(exp,1)
    member(exp,2)
    value=E.read(exp)
    head=(exp/'HEAD.json').read_bytes()
    result=reader.read_wizard(exp,value)
    assert result['TRAIN']['expected_units']==12 and result['CHECK']['expected_units']==24
    assert result['CHECK']['verification']=='METADATA_ONLY'
    request=R.defaults('ALL_BASE_FIXED100',environment='SYNTHETIC')
    progress=[]
    plan=reader.read_wizard(exp,value,request,progress=progress.append)
    assert progress[-1]=='CHECK · ID'
    assert [stage.split(' · ')[1] for stage in progress[1:-1]]==list(TARGETS)
    assert plan['ready'] and not plan['training_started'] and plan['CHECK_arrays_read']==0
    assert plan==R.preview(exp,request,op=plan['operation_id'])
    assert (exp/'HEAD.json').read_bytes()==head
    member(exp,3,targets=[])
    with pytest.raises(RouteError) as err:
        reader.read_wizard(exp,value,request)
    assert err.value.code=='LEARNING_PREVIEW_STALE'


def test_wizard_writer_verifies_head_and_never_redispatches(tmp_path):
    import pytest
    from czi_route import learning_route_freeze as writer
    from czi_route.remote_contracts import RemoteError

    exp=tmp_path/'experiment'
    E.create(exp,'SYN writer',managed=True)
    pid=member(exp,1)
    request=R.defaults('LOCAL_XY_FIXED100',project_id=pid,environment='SYNTHETIC')
    stale=R.preview(exp,request)
    member(exp,2)
    with pytest.raises(RemoteError) as err:
        writer.freeze_wizard(exp,stale)
    assert err.value.code=='LEARNING_PREVIEW_STALE'
    assert not R.index(E.read(exp))['entries']
    plan=R.preview(exp,request)
    stages=[]
    saved,value=writer.freeze_wizard(exp,plan,progress=stages.append)
    assert stages[-1]=='TRAIN · SHA-256'
    assert saved['intent']['preview_id']==plan['id']
    assert saved['intent']['dispatch_state']=='NOT_DISPATCHED'
    head=(exp/'HEAD.json').read_bytes()
    again,new=writer.freeze_wizard(exp,plan)
    assert again==saved and value['revision']==new['revision']
    assert (exp/'HEAD.json').read_bytes()==head
