"""Actual Qt handlers, analytical engine and reopen; live systemd/VNC separate."""
import sys
import time
from unittest.mock import patch

from PySide6.QtWidgets import QApplication
from PySide6.QtCore import QEvent
from czi_route import experiment_manager as E,learning_route as R
from czi_route import learning_route_execution as X
from czi_route.learning_route_ui import TrainingRouteWizard
from czi_route.learning_route_execution_ui import RouteRunDialog
from czi_route.core import TARGETS
from test_learning_route_catalog import member
from test_learning_route_intents_ui import wait
from test_learning_route_intents import request


def settle(app,d,predicate):
    end=time.monotonic()+45
    while not predicate():
        assert time.monotonic()<end,'route monitor did not settle'
        app.processEvents();time.sleep(.01)
    d.timer.stop()
    wait(app,d)


def test_execution_handlers_preflight_fixed_start_and_offline_reopen(tmp_path):
    app=QApplication.instance() or QApplication([])
    exp=tmp_path/'experiment';E.create(exp,'SYN L03 monitor',managed=True)
    t=TARGETS[0];pid=member(exp,0,[t])
    out=R.freeze(exp,R.preview(exp,request('ALL_BASE_FIXED100',[pid],(t,))))
    op=out['intent']['operation_id'];wizard=TrainingRouteWizard(exp,project_id=pid)
    monitor=None
    try:
        wizard.show();wait(app,wizard)
        wizard.saved.setCurrentIndex(wizard.saved.findData(op));wizard.open_saved_button.click();wait(app,wizard)
        assert wizard.execution_button.isEnabled()
        wizard.execution_button.click();monitor=wizard.run_dialogs[0]
        settle(app,monitor,lambda:monitor.view is not None)
        monitor.timer.stop()
        assert monitor.view['state']=='FROZEN' and not monitor.start_button.isEnabled()
        original_snapshot=monitor.reader.request
        def slow(*args,**kwargs):
            time.sleep(.1);return original_snapshot(*args,**kwargs)
        with patch.object(monitor.reader,'request',side_effect=slow):
            monitor.refresh()
            assert monitor.task_kind=='refresh' and monitor.prepare_button.isEnabled()
            monitor.prepare_button.click()
            assert monitor.pending_action is not None
            settle(app,monitor,lambda:monitor.view['preflight'] is not None)
        assert monitor.profiles.rowCount()==1 and monitor.start_button.isEnabled()
        assert 'flow=0.4' in monitor.profiles.item(0,3).text()
        # Exercise the real work path without requiring a systemd user bus
        # in CI. The production launcher is accepted via isolated VNC.
        def local(exp,op,**kw):
            root,i,p=X._open(exp,op,writable=True)
            with X._lock(root):X._ready(root,i,p,python=sys.executable)
            return X.worker(exp,op)
        with patch.object(X,'launch',side_effect=local):
            monitor.start_button.click()
            settle(app,monitor,lambda:monitor.view['state']=='COMPLETE')
        assert monitor.view['terminal']['targets'][t]['dose']['final']==1800
        assert monitor.view['rows'][t]['evidence']['checkpoint_update']==1800
        assert monitor.progress.item(0,3).text()=='100 / 100'
        assert monitor.progress.item(0,6).text().startswith('1800 /')
        assert not monitor.start_button.isEnabled()
        assert monitor.reconcile_button.isEnabled()
        monitor.reconcile_button.click();wait(app,monitor)
        settle(app,monitor,lambda:monitor.verified_stamp is not None)
        assert not monitor.verification_failed
        stamp=monitor.verified_stamp
        # The next automatic refresh must keep success visible. An equal-size
        # overwrite must invalidate it immediately, even before a SHA recheck.
        monitor.refresh();wait(app,monitor)
        assert monitor.verified_stamp==stamp and monitor.results_button.isEnabled()
        path=monitor.root/monitor.view['terminal']['targets'][t]['weights']['file']
        old=path.read_bytes()
        saved=path.with_suffix('.original')
        path.rename(saved)
        path.write_bytes(bytes([old[0]^1])+old[1:])
        monitor.refresh();wait(app,monitor)
        assert monitor.verification_failed and not monitor.results_button.isEnabled()
        assert not monitor.catalog_button.isEnabled() and monitor.reconcile_button.isEnabled()
        monitor.reconcile_button.click();wait(app,monitor)
        assert monitor.verified_stamp is None and monitor.verification_failed
        saved.replace(path)
        monitor.reconcile_button.click();wait(app,monitor)
        settle(app,monitor,lambda:monitor.verified_stamp is not None)
        assert monitor.results_button.isEnabled() and monitor.catalog_button.isEnabled()
        from czi_route.ui_language import application_language
        language=application_language();prev=language.language
        try:
            language.request('en',persist=False);app.processEvents()
            assert monitor.progress.horizontalHeaderItem(0).text()=='Channel'
            assert monitor.view['terminal']['operation_id']==op
            assert 'Verified models: 1/1' in monitor.receive.text()
        finally:language.request(prev,persist=False);app.processEvents()
    finally:
        if monitor:
            monitor.timer.stop();wait(app,monitor);monitor.close()
            app.sendPostedEvents(None,QEvent.DeferredDelete);app.processEvents()
        wait(app,wizard);wizard.close();wizard.deleteLater()
        app.sendPostedEvents(None,QEvent.DeferredDelete);app.processEvents()
    reopened=RouteRunDialog(exp,op)
    try:
        reopened.show();settle(app,reopened,lambda:reopened.view is not None)
        reopened.timer.stop()
        assert reopened.view['state']=='COMPLETE'
        assert reopened.view['terminal']['targets'][t]['model_id']
        assert not reopened.start_button.isEnabled()
    finally:
        reopened.timer.stop();wait(app,reopened);reopened.close();reopened.deleteLater()
        app.sendPostedEvents(None,QEvent.DeferredDelete);app.processEvents()
