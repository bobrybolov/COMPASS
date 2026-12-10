"""Offscreen Qt route with actual owned worker and the two ZIP formats."""
import os,time
from pathlib import Path
os.environ.setdefault('QT_QPA_PLATFORM','offscreen')
from PySide6.QtWidgets import QApplication,QLabel,QFileDialog
from PySide6.QtCore import QSettings,QTimer
from czi_route.analysis_maria_transfer_ui import MariaTransferDialog
from czi_route.analysis_maria_transfer import FULL_OK,DELTA_OK,WAIT_BASE
from czi_route.ui_text import ui
from czi_route.qt_text import display
from czi_route.ui_language import application_language
from test_analysis_maria_transfer import case,make_selection
import pytest

APP=QApplication.instance() or QApplication([])


def wait(predicate,timeout=60):
    end=time.monotonic()+timeout
    while time.monotonic()<end:
        APP.processEvents()
        if predicate():
            for _ in range(3):APP.processEvents();time.sleep(.01)
            if predicate():return
        time.sleep(.01)
    raise AssertionError('AQ03 GUI condition timed out')


@pytest.fixture
def language(tmp_path):
    l=application_language();old=l.settings;lang=l.language;l.settings=QSettings(str(tmp_path/'lang.ini'),QSettings.IniFormat);l.request('ru',persist=False)
    yield l
    for w in APP.topLevelWidgets():
        if isinstance(w,MariaTransferDialog) and w.isVisible():
            w.close();wait(lambda:not w.isVisible())
    l.settings=old;l.request(lang,persist=False);APP.processEvents()


def test_full_delta_export_and_offline_reopen(case,tmp_path,language):
    v=make_selection(case['run'],'647_soma');d=MariaTransferDialog(report_path=case['report'],selection_id=v['id'],maximum_MiB=256)
    d.show();wait(lambda:d.catalogue_data is not None and not d.busy())
    assert d.selection.currentData()==v['id'] and d.selection.findData('LEGACY')>=0
    d.selection.setCurrentIndex(d.selection.findData('LEGACY'))
    assert d.mode.currentData()=='LEGACY' and d.mode.count()==1 and not d.mode.isEnabled()
    d.selection.setCurrentIndex(d.selection.findData(v['id']))
    assert d.mode.currentData()=='FULL' and d.mode.count()==2 and d.mode.isEnabled()
    full=tmp_path/'full.zip';d.destination.setText(str(full));d.preview.click();wait(lambda:not d.busy())
    assert d.preview_value['state']=='READY' and d.table.rowCount()==2 and d.export.isEnabled()
    full.write_bytes(b'SYN occupied destination')
    d.preview.click();wait(lambda:not d.busy())
    assert d.preview_value is None and d.last_display is None and not d.export.isEnabled()
    assert full.read_bytes()==b'SYN occupied destination'
    full.unlink();d.preview.click();wait(lambda:not d.busy())
    assert d.preview_value['state']=='READY' and d.export.isEnabled()
    language.request('en',persist=False);wait(lambda:'Transfer to MARIA' in d.windowTitle())
    assert d.selection.currentData()==v['id'] and d.destination.text()==str(full)
    label=next(x for x in d.findChildren(QLabel) if x.text()==display(ui('Подтверждённая редакция')))
    assert label.text()!='Подтверждённая редакция'
    d.export.click();wait(lambda:not d.busy());assert full.is_file() and d.last_display['state']==FULL_OK and d.last_display['source_selection_id']==v['id']
    assert d.last_display['baseline_report']['report_id']
    d.mode.setCurrentIndex(d.mode.findData('DELTA'))
    assert d.last_display is None and d.status.text()==display(ui('Выберите редакцию и проверьте основание перед сохранением.'))
    out=tmp_path/'delta.zip';d.destination.setText(str(out))
    d.preview.click();wait(lambda:not d.busy());assert d.preview_value['state']==WAIT_BASE and not d.export.isEnabled()
    d.base.setText(str(full));d.base_accepted.setChecked(True);assert not d.raw.isEnabled()
    d.preview.click();wait(lambda:not d.busy());assert d.preview_value['state']=='READY'
    d.export.click();wait(lambda:not d.busy());assert out.is_file() and d.last_display['state']==DELTA_OK
    d.close();wait(lambda:not d.isVisible())
    offline=MariaTransferDialog(offline=True,maximum_MiB=256);offline.show();offline.verify_zip(str(out));wait(lambda:not offline.busy())
    assert offline.last_display['state']==WAIT_BASE and offline.table.rowCount()==2
    offline.base.setText(str(full));offline.recheck.click();wait(lambda:not offline.busy())
    assert offline.last_display['state']==DELTA_OK and not offline.export.isEnabled()
    # Replacing a selected base invalidates the previous match; failed readback
    # must not keep a successful receipt or turn an export action back on.
    foreign=tmp_path/'unrelated.zip';foreign.write_bytes(b'not a package')
    offline.base.setText(str(foreign))
    assert offline.last_display is None and offline.recheck.isEnabled() and not offline.receipt.toPlainText()
    offline.recheck.click();wait(lambda:not offline.busy())
    assert offline.last_display is None and not offline.export.isEnabled()
    offline.base.setText(str(full));offline.recheck.click();wait(lambda:not offline.busy())
    assert offline.last_display['state']==DELTA_OK
    offline.close();wait(lambda:not offline.isVisible())


def test_confirmed_card_entry_and_report_buttons(case,language):
    from czi_route.analysis_anatomical_review_ui import AnatomicalSceneQCDialog
    from czi_route.analysis_report_ui import AnalysisReportPanel
    from czi_route.analysis_anatomical_review import catalogue
    v=make_selection(case['run'],'DAPI_nucleus');d=AnatomicalSceneQCDialog(case['run'])
    d.show();wait(lambda:d.catalog is not None and d.task is None)
    assert not d.transfer.isEnabled()
    row=next(r for r in catalogue(case['run'])['drafts'] if r['selection_id']==v['id'])
    d.drafts.setCurrentIndex(d.drafts.findData(row['draft_id']));d.open_saved.click();wait(lambda:d.bundle is not None and d.task is None)
    assert d.transfer.isEnabled() and d.transfer.objectName()=='aq03FromSelection'
    d.close();wait(lambda:not d.isVisible())
    panel=AnalysisReportPanel();assert panel.maria_open.isEnabled() and not panel.maria_export.isEnabled()
    panel.table_timer.stop();panel.close()


def test_file_picker_title_and_filter_render_in_current_language(tmp_path,language):
    from czi_route.analysis_file_dialogs import open_file
    p=tmp_path/'fixture.zip';p.write_bytes(b'SYN')
    language.request('en',persist=False)
    observed=[]
    def select():
        d=APP.activeModalWidget()
        observed.append((d.windowTitle(),d.selectedNameFilter(),d.labelText(QFileDialog.Accept)))
        d.selectFile(str(p));d.accept()
    QTimer.singleShot(0,select)
    title=ui('Открыть проверяемый комплект MARIA');f=ui('Комплект MARIA (*.zip)')
    selected,kind=open_file(None,title,str(p),f)
    assert selected==str(p) and kind==str(f) and observed==[(display(title),display(f),display(ui('Открыть')))]
    assert observed[0][0]!=str(title)
