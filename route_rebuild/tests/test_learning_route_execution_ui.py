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
        # A failed second preflight must survive a fresh monitor poll. The
        # first success no longer authorizes starting or fills the profile.
        from czi_route.remote_contracts import RemoteError
        failure=RemoteError('LEARNING_DISK','Нет запаса диска для полного состояния, моделей и временной записи.',
                            required_bytes=51*1024**3,available_bytes=45*1024**3)
        with patch.object(X,'_resource',side_effect=failure), patch.object(monitor,'show_view',wraps=monitor.show_view) as drawn:
            monitor.prepare_button.click()
            # Clearing the table is immediate. The queued asynchronous read
            # after the failure must finish before the next explicit refresh.
            settle(app,monitor,lambda:monitor.last_error is not None and drawn.call_count>=2)
        monitor.refresh();wait(app,monitor)
        assert not monitor.start_button.isEnabled() and monitor.profiles.rowCount()==0
        assert '45.00 GiB' in monitor.info.text() and '51.00 GiB' in monitor.info.text()
        monitor.prepare_button.click()
        settle(app,monitor,lambda:monitor.view['preflight'] is not None)
        assert monitor.start_button.isEnabled() and monitor.profiles.rowCount()==1
        monitor.python='/other/bin/python'
        monitor.refresh();wait(app,monitor)
        assert not monitor.start_button.isEnabled() and monitor.profiles.rowCount()==0
        monitor.python=None;monitor.refresh();wait(app,monitor)
        assert monitor.start_button.isEnabled()
        from czi_route.learning_route_execution_ui import label
        from czi_route.qt_text import display
        for state in ('PAUSED','PAUSED_DISK','PAUSED_LIMIT'):
            monitor.draw_stages(dict(monitor.view,state=state,active=False))
            assert monitor.stages.item(4,1).text()==display(label(state))
        monitor.draw_stages(monitor.view)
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


def test_training_page_reopens_catalog_only_project_without_rebinding_train(tmp_path):
    """The catalog fixture declares fields but deliberately has no per-field CZI hashes."""
    import pytest
    from czi_route.core import RouteError
    from czi_route.datasets import annotation_task_metadata, training_coverage
    from czi_route.gui import RouteWindow
    from czi_route.training_plan import train_sources

    app = QApplication.instance() or QApplication([])
    exp = tmp_path / 'experiment'
    E.create(exp, 'SYN archive', managed=True)
    member(exp, 1)
    window = RouteWindow(tmp_path / 'project-1')
    page = window.training_page
    try:
        assert window.sample_table.rowCount() == 6 and window.sample_table.item(0, 3).text() == '—'
        assert 'SHA-256' in window.sample_info.toPlainText()
        assert window.finetune_page.plan is None
        assert 'TRAIN_SOURCE_SHA_INVALID' in window.finetune_page.detail.toPlainText()
        project = window.project
        with patch('numpy.load', side_effect=AssertionError('metadata only')):
            sample = project.get('sample', 'current')
            page.set_project(project)
            page.show_readiness()
            coverage = training_coverage(project)
            assert coverage['expected_units'] == page.coverage.rowCount() == 6
            assert coverage['training_blockers'].count('TRAIN_SOURCE_SHA_INVALID') == 1
            assert all(row['source_sha256'] is None and row['reference_id'] is None
                       and row['state'] == 'TRAIN_SOURCE_SHA_INVALID' for row in coverage['rows'])
            assert 'SHA-256' in page.coverage.item(0, 2).text()
            details = page.detail.toPlainText()
            assert 'SHA-256' in details and all(details.count(f'TRAIN_{i}') == 1 for i in (1, 2))
            assert 'CHECK_' not in details and project.get('sample', 'current') == sample
            task = dict(scene_key='TRAIN_1', role='TRAIN', source_sha256='a'*64)
            with pytest.raises(RouteError) as exc:
                annotation_task_metadata(project, task, training=True)
            assert exc.value.code == 'TRAIN_SOURCE_SHA_INVALID'
            # A repaired row must not repair or hide its neighbour. CHECK is metadata only.
            sample['selected'][0]['source_sha256'] = 'a' * 64
            for invalid in [None, '', 'z'*64, 42, '0'*63]:
                sample['selected'][1]['source_sha256'] = invalid
                project.put('sample', 'current', sample)
                rows = training_coverage(project)['rows']
                assert [r['state'] for r in rows] == ['MISSING_FROZEN_REFERENCE']*3 + ['TRAIN_SOURCE_SHA_INVALID']*3
            sample['selected'][1]['source_sha256'] = 'b' * 64
            project.put('sample', 'current', sample)
            assert 'TRAIN_SOURCE_SHA_INVALID' not in training_coverage(project)['training_blockers']
            page.set_project(project)
            assert all('SHA-256' not in page.coverage.item(i, 2).text() for i in range(6))
            with pytest.raises(RouteError) as exc:
                train_sources(project)
            assert exc.value.code == 'CHECK_SOURCE_SHA_INVALID'
            for i, row in enumerate(sample['selected'][2:]):
                row['source_sha256'] = str(i)*64
            project.put('sample', 'current', sample)
            with pytest.raises(RouteError) as exc:
                train_sources(project)
            assert exc.value.code == 'SAMPLE_METADATA_INCOMPLETE'
            sample['selected'][-1]['source_sha256'] = 'A'*64
            project.put('sample', 'current', sample)
            with pytest.raises(RouteError) as exc:
                train_sources(project)
            assert exc.value.code == 'CHECK_TRAINING_FORBIDDEN'
    finally:
        window.close()
        window.deleteLater()
        app.sendPostedEvents(None, QEvent.DeferredDelete)
