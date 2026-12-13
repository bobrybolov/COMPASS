"""Qt route handlers on an isolated synthetic experiment, no remote operations."""
import time
from PySide6.QtWidgets import QApplication
from czi_route import experiment_manager as E
from czi_route.learning_catalog_versions_ui import Catalog
from czi_route.learning_route_history_ui import ArchiveDialog
from czi_route.core import TARGETS
from test_learning_route_catalog import member, train
from unittest.mock import patch
from czi_route.remote_contracts import RemoteError


def wait(app, owner):
    end=time.monotonic()+30
    while owner.task is not None and time.monotonic()<end:
        app.processEvents();time.sleep(.01)
    app.processEvents()
    assert owner.task is None


def test_new_catalog_handlers_roster_archive_and_choose(tmp_path):
    app=QApplication.instance() or QApplication([])
    exp=tmp_path/'experiment'
    E.create(exp,'SYN GUI',managed=True)
    p=member(exp,0,TARGETS[:2])
    run=train(exp,[p])
    before=E.read(exp)
    catalog=Catalog(exp)
    try:
        catalog.show();wait(app,catalog)
        assert catalog.value is not None and catalog.projects.count()==1
        assert catalog.members['participants'][0]['declared']=={'TRAIN':2,'CHECK':4}
        catalog.verify_train.click();wait(app,catalog)
        assert len(catalog.verified_roster['verified_source_ids'])==4
        assert catalog.save_roster_button.isEnabled()
        catalog.save_roster_button.click();wait(app,catalog)
        assert catalog.samples.item(0,0).text()=='TRAIN'
        catalog.verify_check.click();wait(app,catalog)
        assert catalog.verified_roster['role']=='CHECK'
        assert len(catalog.verified_rosters[(p,'TRAIN')]['verified_source_ids'])==4
        assert len(catalog.verified_rosters[(p,'CHECK')]['verified_source_ids'])==8
        assert catalog.samples.item(0,0).text()=='TRAIN'
        assert catalog.save_roster_button.text().endswith('CHECK')
        catalog.save_roster_button.click();wait(app,catalog)
        archive=ArchiveDialog(exp,catalog)
        try:
            archive.show()
            archive.report.setText(str(run/'targets'/TARGETS[0]/'training-report.json'))
            archive.plan.setText(str(run/'plan.json'))
            archive.inspect_button.click();wait(app,archive)
            assert archive.rows[0]['initial_eligible'] and archive.adopt_button.isEnabled()
            archive.adopt_button.click();wait(app,archive)
            assert len(E.read(exp)['models'])==1
            # Reimporting the same observation must not create another model.
            archive.adopt_button.click();wait(app,archive)
            assert len(E.read(exp)['models'])==1
        finally:archive.close()
        catalog.refresh();wait(app,catalog)
        h=catalog.history_panel
        assert h.table.rowCount()==1
        h.verify_button.click();wait(app,catalog)
        assert h.choose_button.isEnabled()
        h.choose_button.click()
        assert catalog.tabs.currentIndex()==2
        assert catalog.model.currentData() in E.read(exp)['models']
        # Rechecking a previously verified model must revoke its provisional
        # GUI selection if the evidence becomes unavailable.
        catalog.tabs.setCurrentIndex(4)
        with patch.object(E,'checked',side_effect=RemoteError('SYN_MISSING','Synthetic missing bytes')):
            h.verify_button.click();wait(app,catalog)
        assert not h.choose_button.isEnabled() and h.verified is None
        assert set(E.read(exp)['runs'])==set(before['runs'])
    finally:
        catalog.close();app.processEvents()


def test_volume_proof_change_withdraws_stale_preview(tmp_path):
    from czi_route.learning_catalog_ui import CatalogDialog
    app=QApplication.instance() or QApplication([])
    root=tmp_path/'experiment'
    E.create(root,'SYN receipt',managed=True)
    pid=member(root,0,TARGETS)
    snapshot=E.read(root)
    with patch.object(E,'read',side_effect=AssertionError('unexpected synchronous registry read')):
        d=CatalogDialog(root,'SOURCES',project_id=pid,snapshot=snapshot)
    try:
        d.show();app.processEvents()
        assert d.proof_row.isVisible()
        d.preview={'old':True};d.apply_button.setEnabled(True);d.table.setRowCount(2)
        d.volume_authority.setText('receipt.json')
        assert not d.apply_button.isEnabled() and d.preview is None and d.table.rowCount()==0
        d.path.setText('another/input.json')
        assert not d.volume_authority.text()
    finally:
        d.close();app.processEvents()
