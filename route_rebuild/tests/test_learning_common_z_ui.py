"""Actual Qt handlers; the pinned U0 and systemd path are checked separately in VNC."""
import time
from PySide6.QtWidgets import QApplication
from learning_z_fixture import create
from test_learning_common_z import sidecar
from czi_route import learning_z_jobs as J
from czi_route.learning_z_ui import CommonZDialog
from czi_route.core import TARGETS


def wait(app,d,condition=lambda:True):
    end=time.monotonic()+240
    while d.task is not None or not condition():
        assert time.monotonic()<end, d.status.text()
        app.processEvents();time.sleep(.015)
    d.timer.stop();app.processEvents()


def test_common_z_handlers_prepare_freeze_reopen_localization(tmp_path,sidecar,monkeypatch):
    app=QApplication.instance() or QApplication([])
    root=tmp_path/'experiment';create(root,2,targets=[TARGETS[0]],check=1)
    d=CommonZDialog(root);d.show()
    try:
        wait(app,d,lambda:d.value is not None)
        assert d.environment.currentData()=='SYNTHETIC'
        for target,b in d.channels.items():b.setChecked(target==TARGETS[0])
        d.sidecar.setText(sidecar);d.preview_button.click();wait(app,d)
        assert d.seats.rowCount()==4 and d.freeze_button.isEnabled()
        d.minutes.setValue(121);assert not d.freeze_button.isEnabled()
        d.preview_button.click();wait(app,d);assert d.freeze_button.isEnabled()
        def local(g,**kw):
            J._set_control(g,'RUN');J.run(g);return 'CI_SYN'
        monkeypatch.setattr(J,'launch',local)
        d.freeze_button.click();wait(app,d,lambda:d.current is not None)
        assert d.current['state']['state']=='FROZEN'
        assert d.candidates.rowCount()>3 and d.field_detail.rowCount()==4
        ident=d.current['selected']['id']
        assert d.saved.count()==1
        d.open_button.click();wait(app,d)
        assert d.current['selected']['id']==ident and not d.resume_button.isEnabled()
        from czi_route.ui_language import application_language
        lang=application_language();prev=lang.language
        try:
            lang.request('en',persist=False);app.processEvents()
            assert d.preview_button.text()=='Verify TRAIN and all three methods'
            assert d.candidates.horizontalHeaderItem(3).text()=='Mean AP50 across n'
            assert 'Common Z set frozen' in d.stage.text() and 'Common Z set frozen' in d.saved.currentText()
            assert 'Z_SELECTED' not in d.stage.text() and 'FIXED_METHOD_PRIORITY' not in d.winners.text()
            assert '0/0' not in d.progress.format() and 'Remaining:' not in d.stage.text()
            assert d.candidates.item(0,0).text().startswith('AF488')
            assert d.current['selected']['id']==ident
        finally:lang.request(prev,persist=False);app.processEvents()
    finally:
        wait(app,d);d.close();app.processEvents()
