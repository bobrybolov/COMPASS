"""L05 Qt handlers; the separate VNC run exercises real dispatch."""
import time
from PySide6.QtWidgets import QApplication
from PySide6.QtCore import Qt
from czi_route import (experiment_manager as E,learning_evaluation_report as Report,
    learning_check3d_v2 as C3,learning_results as Q,learning_jobs as Jobs,learning_run as L)
from czi_route.core import TARGETS,file_hash
from czi_route.learning_evaluation_ui import Dialog
from learning_z_fixture import create
from test_learning_evaluation import train
from test_learning_common_z_ui import wait

T=TARGETS[0]

def test_l05_actual_handlers_and_language_keep_scope(tmp_path,monkeypatch):
    app=QApplication.instance() or QApplication([])
    root=tmp_path/'exp';a,b=create(root,2,targets=[T],check=1)
    run,models=train(root,tmp_path/'runs',[a,b])
    training_sha=file_hash(run/'plan.json')
    d=Dialog(run,root,snapshot=E.read(root));d.show()
    def execute(r,**kwargs):
        assert kwargs['maximum_seconds']==7200
        from czi_route.learning_workflow import read_check
        selected=read_check(r)
        xy=Q.check(r);C3.execute(r,selected['assembly'],xy=xy)
        Report.publish(r);Q.report(r)
    monkeypatch.setattr(Jobs,'launch_check',execute)
    try:
        assert callable(d.metric)  # Qt's paint device metric must remain callable.
        assert d.scope.currentData()=='EXPLICIT'
        assert {d.projects.item(i).data(Qt.UserRole) for i in range(d.projects.count()) if d.projects.item(i).checkState()==Qt.Checked}=={a,b}
        d.budget.setValue(120)
        d.scope.setCurrentIndex(d.scope.findData('ALL_ACTIVE'))
        d.extras.item(0).setCheckState(Qt.Checked)
        d.preview_button.click();wait(app,d,lambda:d.shown is not None)
        assert d.shown['evaluation']['logical_units']==6
        assert d.roster.rowCount()==6
        d.start_button.click();wait(app,d)
        d.load_report();wait(app,d,lambda:d.report and d.report['completed']==12)
        assert file_hash(run/'plan.json')==training_sha
        d.level_filter.setCurrentIndex(d.level_filter.findData('3D'))
        d.metric_filter.setCurrentIndex(d.metric_filter.findData('AP75'))
        d.after.setCurrentIndex(d.after.findData('CHILD'))
        assert d.fields.rowCount()==4 and len(d.chart.rows)==2
        d.fields.selectRow(1)
        selected=d.visible_rows[d.fields.currentRow()]
        assert d.open_button.isEnabled() and not d.prev_page.isEnabled() and not d.next_page.isEnabled()
        assert d.fields.item(1,10).text()==selected['weights_sha256']
        assert d.fields.item(1,11).text()==selected['inference_profile_sha256']
        a,b=d.before.currentData(),d.after.currentData()
        d.after.setCurrentIndex(d.after.findData(a))
        assert (d.before.currentData(),d.after.currentData())==(b,a)
        d.before.setCurrentIndex(d.before.findData(a))
        assert (d.before.currentData(),d.after.currentData())==(a,b)
        d.metric_filter.setCurrentIndex(d.metric_filter.findData('dice'))
        assert d.visible_rows[d.fields.currentRow()]==selected
        d.metric_filter.setCurrentIndex(d.metric_filter.findData('AP75'))
        d.draw(keep_page=True)
        assert d.visible_rows[d.fields.currentRow()]['seat']==selected['seat']
        assert d.visible_rows[d.fields.currentRow()]['variant']==selected['variant']
        stamp=file_hash(run/'EVALUATION_HEAD.json')
        from czi_route.ui_language import application_language
        lang=application_language();previous=lang.language
        try:
            lang.request('en',persist=False);app.processEvents()
            assert d.preview_button.text()=='Verify roster and weights'
            assert d.tabs.tabText(1)=='CHECK · paired measurements'
            assert d.metric_filter.currentData()=='AP75' and d.level_filter.currentData()=='3D'
            import re
            assert all(not re.search(r'[А-Яа-яЁё]',d.fields.item(i,8).text()) for i in range(d.fields.rowCount()))
            from czi_route.learning_evaluation_ui import _status
            from czi_route.qt_text import display
            assert display(_status('Нет общего эталона P10.'))=='No common P10 reference.'
            assert file_hash(run/'EVALUATION_HEAD.json')==stamp
        finally:lang.request(previous,persist=False);app.processEvents()
        d.metric_filter.setCurrentIndex(d.metric_filter.findData('P10_BIAS'))
        d.level_filter.setCurrentIndex(d.level_filter.findData('XY'))
        assert d.metric_filter.currentData()=='AP50'
        assert not d.metric_filter.model().item(d.metric_filter.findData('dice')).isEnabled()
        d.level_filter.setCurrentIndex(d.level_filter.findData('3D'))
        assert d.metric_filter.model().item(d.metric_filter.findData('dice')).isEnabled()
        d.choices[T].setCurrentIndex(d.choices[T].findData('CHILD'))
        d.check_admission.click();wait(app,d,lambda:d.admission is not None)
        assert d.admission['state']=='WAIT_ADMISSION'
        assert not d.publish_button.isEnabled() and not d.apply_button.isEnabled()
        offline=Dialog(run,None,snapshot=None);offline.show()
        try:
            wait(app,offline,lambda:offline.report is not None)
            assert not offline.start_button.isEnabled() and not offline.reconcile_button.isEnabled()
            assert not offline.check_admission.isEnabled() and file_hash(run/'EVALUATION_HEAD.json')==stamp
        finally:offline.close();app.processEvents()
        head=run/'EVALUATION_HEAD.json'
        original=head.read_bytes()
        # Even a valid result file must not be shown under a changed HEAD.
        from czi_route import learning_evaluation_ui as screen
        read_masks=screen._verified_masks
        def replace_head(root, rows):
            loaded=read_masks(root,rows)
            head.unlink()
            return loaded
        d.fields.selectRow(0)
        with monkeypatch.context() as context:
            context.setattr(screen,'_verified_masks',replace_head)
            d.open_button.click();wait(app,d)
        assert not head.exists() and d.report is None and not d.views
        head.write_bytes(original);d.poll();wait(app,d,lambda:d.report is not None)
        for corrupt in (None,b'{}'):
            if corrupt is None:head.unlink()
            else:head.write_bytes(corrupt)
            d.poll();wait(app,d)
            assert d.report is None and d.admission is None and d.fields.rowCount()==0
            assert not d.open_button.isEnabled() and not d.check_admission.isEnabled()
            assert not d.apply_button.isEnabled() and not d.publish_button.isEnabled()
            head.write_bytes(original);d.poll();wait(app,d,lambda:d.report is not None)
            assert d.fields.rowCount()>0

    finally:
        wait(app,d);d.close();app.processEvents()


def test_gt_edges_keep_touching_ids_and_respect_background():
    import numpy as np
    from czi_route.learning_viewer import _gt_edges
    gt=np.zeros((7,11),np.uint32)
    gt[1:6,1:5]=8
    gt[1:6,5:10]=2**31
    edges=_gt_edges(gt)
    assert edges[3].tolist()==[False,True,False,False,True,True,False,False,False,True,False]
    assert not edges[0].any()
    assert _gt_edges(np.ones((1,1),np.uint32)).item()
    assert np.array_equal(_gt_edges(gt.T),edges.T)


def test_mask_view_refuses_replaced_unit_even_with_another_valid_file(tmp_path,monkeypatch):
    from czi_route import learning_viewer as viewer, learning_evaluation_ui as screen
    from czi_route.remote_contracts import RemoteError
    import pytest
    file=tmp_path/'unit.json'
    file.write_bytes(b'{}')
    rows=[dict(unit_file=file.name,unit_sha256=file_hash(file))]
    def changed(*args):
        file.write_bytes(b'{"other":true}')
        return []
    monkeypatch.setattr(viewer,'load_rows',changed)
    with pytest.raises(RemoteError):
        screen._verified_masks(tmp_path,rows)
    monkeypatch.setattr(viewer,'load_rows',lambda *_:pytest.fail('Loaded a replacement unit'))
    with pytest.raises(RemoteError):
        screen._verified_masks(tmp_path,rows)
