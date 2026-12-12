"""L06 UI handlers. Display-only stress rows are not scientific observations."""
import time
from PySide6.QtCore import Qt,QEvent
from PySide6.QtWidgets import QApplication,QVBoxLayout
from czi_route.qt_text import QDialog,QTableWidget,QTableWidgetItem
from czi_route.learning_gui_support import PageRows,label
from czi_route.learning_route_ui import TrainingRouteWizard
from czi_route import experiment_manager as E,learning_route as R
from czi_route.core import TARGETS
from czi_route.ui_language import application_language
from czi_route.ui_text import ui
from test_learning_route_catalog import member
from test_learning_route_intents_ui import wait


def flush(app):
    app.sendPostedEvents(None,QEvent.DeferredDelete);app.processEvents()


def test_paging_full_roster_language_refresh_identity():
    app=QApplication.instance() or QApplication([])
    d=QDialog();layout=QVBoxLayout(d);table=QTableWidget(0,3);layout.addWidget(table)
    table.setHorizontalHeaderLabels([ui('Стек'),ui('Канал'),ui('Состояние')])
    pager=PageRows(table,layout,key=lambda r:r['id'],cells=lambda r:(r['id'],r['target'],label(r['state'])))
    records=[dict(id=f'SYN-display-{i:04d}',target=TARGETS[i%3],state='WAIT_GT') for i in range(3200)]
    language=application_language();previous=language.language
    try:
        d.show();pager.set(records);app.processEvents()
        assert len(pager.records)==3200 and table.rowCount()==60
        for _ in range(4):pager.next.click()
        assert pager.page==4
        table.selectRow(9);key=pager.record()['id']
        signals=[];table.itemChanged.connect(lambda *_:signals.append(True))
        language.request('en',persist=False);app.processEvents()
        assert pager.record()['id']==key and pager.page==4 and not signals
        assert pager.next.text()=='Next page'
        assert table.item(9,2).text()!='Нужна готовая GT'
        # Reordering on a metadata refresh follows the selected identity.
        pager.set(list(reversed(records)))
        assert pager.record()['id']==key and pager.page==(3199-249)//60
        assert not signals and len(pager.records)==3200
        pager.set([r for r in records if r['id']!=key])
        assert pager.record() is None and len(pager.records)==3199
        # Explicit page navigation is never a compute or selection event.
        pager.page=53;pager.draw();assert table.rowCount()==19 and not pager.next.isEnabled()
        language.request('ru',persist=False);app.processEvents()
        assert pager.next.text()=='Следующая страница'
    finally:
        language.request(previous,persist=False);d.close();d.deleteLater();flush(app)


def test_wizard_seven_steps_missing_annotation_and_stale_prefill(tmp_path):
    app=QApplication.instance() or QApplication([])
    exp=tmp_path/'experiment';E.create(exp,'L06 isolated SYN',managed=True)
    a=member(exp,0);b=member(exp,1,TARGETS[:2])
    d=TrainingRouteWizard(exp,project_id=a,preset='ALL_BASE_FIXED100')
    seen=[];d.annotationRequested.connect(seen.append)
    try:
        d.show();wait(app,d)
        assert d.tabs.count()==7 and d.scope.currentData()=='ALL_ACTIVE'
        d.next_button.click();assert d.tabs.currentIndex()==1
        missing=next(i for i,r in enumerate(d.source_pager.visible) if r['project_id']==b and r['target']==TARGETS[-1])
        d.sources.selectRow(missing);d.train_task_button.click()
        assert seen[-1]['project_id']==b and seen[-1]['target']==TARGETS[-1] and seen[-1]['source_id'] is None
        d.back_button.click();assert d.tabs.currentIndex()==0
        d.preview_button.click();wait(app,d)
        assert d.tabs.currentIndex()==6 and not d.current_preview['ready'] and not d.freeze_start_button.isEnabled()
        assert not E.read(exp)['runs']
    finally:
        wait(app,d);d.close();d.deleteLater();flush(app)
    # A saved explicit selection must not quietly drop an old unavailable ID.
    row=next(s for s in E.latest_sources(E.read(exp)) if s['project_id']==a and s['target']==TARGETS[0] and s['role']=='TRAIN')
    stale='f'*64
    d=TrainingRouteWizard(exp,preset='JOINT_BASE',prefill=dict(targets=[TARGETS[0]],source_ids=[row['id'],stale],environment='SYNTHETIC',route='XY'))
    try:
        d.show();wait(app,d)
        assert d.explicit.isChecked() and stale in d.request()['source_ids']
        assert d.request()['project_ids']==[a]
        d.refresh_button.click();wait(app,d)
        assert stale in d.request()['source_ids']
        d.preview_button.click();wait(app,d)
        assert not d.current_preview['ready'] and any(r['code']=='LEARNING_STALE_SOURCE' for r in d.current_preview['blockers'])
        assert not E.read(exp)['runs']
    finally:
        wait(app,d);d.close();d.deleteLater();flush(app)


def test_freeze_open_monitor_preserves_generation_without_dispatch(tmp_path):
    app=QApplication.instance() or QApplication([])
    exp=tmp_path/'experiment';E.create(exp,'SYN freeze-open',managed=True)
    pid=member(exp,0,[TARGETS[0]])
    d=TrainingRouteWizard(exp,project_id=pid,preset='ALL_BASE_FIXED100')
    monitor=None
    try:
        d.show();wait(app,d)
        for t in TARGETS[1:]:d.channels[t].setChecked(False)
        d.preview_button.click();wait(app,d)
        assert d.current_preview['ready']
        signature=d.current_preview['training_signature']
        d.freeze_start_button.click();wait(app,d)
        assert d.saved_result['intent']['training_signature']==signature
        monitor=d.run_dialogs[-1]
        end=time.monotonic()+45
        while monitor.view is None and time.monotonic()<end:
            app.processEvents();time.sleep(.01)
        monitor.timer.stop();wait(app,monitor)
        assert monitor.view['state']=='FROZEN' and not monitor.view['active']
        assert len(E.read(exp)['runs'])==1 and not monitor.start_button.isEnabled()
        from czi_route.operation_history import experiment_rows
        rows=experiment_rows(E.read(exp),exp)
        assert any(r['context']['run_id']==monitor.op and r['context']['target']==TARGETS[0] and r['verified'] is None for r in rows)
    finally:
        if monitor:monitor.timer.stop();wait(app,monitor);monitor.close();flush(app)
        wait(app,d);d.close();d.deleteLater();flush(app)


def test_historical_result_keeps_weight_receipt_and_report_without_catalog_model(tmp_path):
    from czi_route.learning_legacy_results_ui import LegacyResults
    from czi_route.core import atomic_json,file_hash
    app=QApplication.instance() or QApplication([])
    exp=tmp_path/'experiment';E.create(exp,'SYN historical result',managed=True)
    run=tmp_path/'run';run.mkdir()
    report=run/'training-report.json'
    atomic_json(report,dict(selection={'state':'FIXED_DOSE'},scientific_qualification=False))
    t=TARGETS[0]
    intent=dict(route='XY',request=dict(environment='SYNTHETIC',model_engine='ANALYTICAL'))
    terminal=dict(targets={t:dict(state='FINAL_MODEL_READY',epochs=100,model_id=None,dose=dict(final=1800,search=0),
        weights=dict(sha256='a'*64),report=dict(file=report.name,sha256=file_hash(report),bytes=report.stat().st_size))})
    d=LegacyResults(exp,run,intent,terminal)
    try:
        d.show();wait(app,d)
        assert not d.compare.isEnabled() and not d.catalog.isEnabled()
        assert d.table.rowCount()==1 and d.table.item(0,3).text()=='1800'
        d.report_button.click();wait(app,d)
        assert len(d.views)==1 and d.views[0].isVisible()
        assert not E.read(exp)['runs']
    finally:
        for child in list(d.views):child.close()
        wait(app,d);d.close();d.deleteLater();flush(app)
