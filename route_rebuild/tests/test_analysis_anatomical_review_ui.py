"""Installed/offscreen AQ02 user-route checks on invented masks only."""
from pathlib import Path
import os,time
os.environ.setdefault('QT_QPA_PLATFORM','offscreen')
from PySide6.QtWidgets import QApplication
from PySide6.QtCore import QSettings
from PySide6.QtTest import QTest
import pytest

from czi_route import analysis as A
from czi_route.analysis_anatomical_review_ui import AnatomicalSceneQCDialog
from czi_route.analysis_anatomical_review import read_selection
from czi_route.analysis_synthetic import create_fixture
from czi_route.analysis_sources import resolve_segmentation
from czi_route.project import Project
from czi_route.ui_language import application_language
from czi_route.qt_text import QMessageBox

APP=QApplication.instance() or QApplication([])
ACTOR='AUTOMATED_AQ02_GUI_TEST'


def wait(predicate,timeout=30):
    deadline=time.monotonic()+timeout
    while time.monotonic()<deadline:
        APP.processEvents()
        if predicate():
            for _ in range(3):APP.processEvents();time.sleep(.01)
            if predicate():return
        time.sleep(.01)
    raise AssertionError('AQ02 GUI condition timed out')


@pytest.fixture
def ui_run(tmp_path):
    locale=application_language();old=locale.settings;language=locale.language;locale.settings=QSettings(str(tmp_path/'ui.ini'),QSettings.IniFormat);locale.request('ru',persist=False)
    f,profiles=create_fixture(tmp_path/'input',scenes=2,objects_per_scene=3);p=Project(tmp_path/'project',title='SYN AQ02 GUI',specimen='SYN');root=A.create_analysis(p,[resolve_segmentation(f)],profiles,review_required=True)
    yield root
    for w in APP.topLevelWidgets():
        if isinstance(w,AnatomicalSceneQCDialog) and w.isVisible():
            w.dirty=False;w.close();wait(lambda:not w.isVisible())
    locale.settings=old;locale.request(language,persist=False);APP.processEvents();p.close()


def dialog(root):
    d=AnatomicalSceneQCDialog(root,actor=ACTOR);d.show();wait(lambda:d.catalog is not None and d.task is None);return d


def prepare(d,target,preview=False):
    d.tabs.setCurrentIndex(0);d.channel.setCurrentIndex(d.channel.findData(target));d.z_ack.setChecked(True)
    if preview:
        d.preview.click();wait(lambda:d.task is None and d.bundle and d.bundle['queue']['target']==target);return
    d.freeze.click();wait(lambda:d.task is None and d.frozen_profile is not None);d.prepare.click();wait(lambda:d.task is None and d.bundle and d.bundle.get('draft') and d.bundle['queue']['target']==target)


def attest(d,*,advance_z=False):
    scene=d.selected_scene();d.inspect.click();wait(lambda:d.viewer is not None and d.viewer.isVisible());v=d.viewer
    assert v.data['unit']['scene_id']==scene and v.data['unit']['target']==d.bundle['queue']['target']
    wait(lambda:v.attest_button.isEnabled())
    assert v.raw_scene is not None and v.raw_seen and v.mask_seen and len(v.raw_scene['available'])==len(v.data['unit']['grid']['context_source_z'])
    if advance_z:
        v.z.stepBy(1);v.masks.setChecked(False);v.masks.setChecked(True)
        # In anatomical mode clicking an object addresses its orthogonal cursor.
        import numpy as np
        plane=v.labels[v.data['unit']['grid']['context_source_z'].index(v.z.value())];yx=np.argwhere(plane>0)[0];v.pick('XY',int(yx[1]),int(yx[0]));assert v.y.value()==yx[0] and v.x.value()==yx[1]

    z=v.z.value();v.attest_button.click();wait(lambda:d.viewer is None);assert d.rows[scene]['view']['source_z']==z;return scene,z


def test_preview_translated_view_save_reopen_and_confirm(ui_run,monkeypatch):
    root=ui_run;d=dialog(root);prepare(d,'647_soma',preview=True);assert d.bundle['draft'] is None and d.frozen_profile is None and not d.exclude.isEnabled()
    prepare(d,'647_soma');assert d.bundle['draft']['target']=='647_soma' and not d.approve.isEnabled()
    first,z=attest(d,advance_z=True);identity=d.bundle['queue']['id'];d.exclusion_reason.setCurrentIndex(d.exclusion_reason.findData('LIKELY_OUTSIDE_TARGET_REGION'));d.geometry.setChecked(True);d.exclude.click();wait(lambda:d.task is None);assert d.rows[first]['decision']=='EXCLUDE'
    # The modal dialog opts into safe live translation; field/filter/Z remain.
    d.filter.setCurrentIndex(d.filter.findData('ALL'));wait(lambda:d.task is None);before=deepcopy_nav=dict(d.nav);chosen=d.selected_scene();application_language().request('en',persist=False);wait(lambda:application_language().language=='en');assert 'Anatomical scene QC' in d.windowTitle() and d.bundle['queue']['id']==identity and d.selected_scene()==chosen and d.nav==before
    d.save.click();wait(lambda:d.task is None and not d.dirty);draft=d.bundle['draft'];d.close();wait(lambda:not d.isVisible())
    d=dialog(root);d.drafts.setCurrentIndex(d.drafts.findData(draft['draft_id']));d.open_saved.click();wait(lambda:d.task is None and d.bundle is not None);assert d.bundle['draft']==draft and d.nav==before
    d.next.click();wait(lambda:d.task is None);second,_=attest(d);assert second!=first;d.keep.click();wait(lambda:d.task is None);assert d.approve.isEnabled()
    monkeypatch.setattr(QMessageBox,'question',lambda *args,**kwargs:QMessageBox.Yes);d.approve.click();wait(lambda:d.task is None and d.bundle.get('selection'));v=read_selection(root,d.bundle['selection']['id'],fresh=True);assert v['effective_included_scenes']==[second] and v['geometry_requested_scenes']==[first]
    assert all(x['baseline']['N']==6 and x['anatomical_selected']['N']==3 for x in v['summary']['channels']);assert A.read_run(root)[2]['state']=='WAIT_QC_REVIEW';assert not d.save.isEnabled();d.close();wait(lambda:not d.isVisible())


def test_each_channel_source_and_original_technical_gate(ui_run):
    from czi_route.analysis_ui import AnalysisPage
    page=AnalysisPage();assert page.anatomical_qc.objectName()=='open-anatomical-scene-qc';assert 'AF488' in page.new_cohort.text();page.timer.stop();page.debounce.stop();page.close()
    d=dialog(ui_run)
    for target in ('488_soma','DAPI_nucleus'):
        prepare(d,target);assert d.bundle['queue']['target']==target;scene,_=attest(d);d.keep.click();wait(lambda:d.task is None);d.save.click();wait(lambda:d.task is None and not d.dirty);assert d.rows[scene]['decision']=='INCLUDE'
    d.close();wait(lambda:not d.isVisible())


def test_failed_worker_and_close_at_safe_boundary(ui_run):
    from threading import Event
    from czi_route.core import RouteError

    d=dialog(ui_run);results=[]
    def broken(boundary):
        boundary();raise RouteError('SYN_AQ02_WORKER','SYN injected read failure')
    d.start_task(broken,results.append);wait(lambda:d.task is None)
    assert not results and d.bundle is None and 'SYN injected read failure' in d.status.text()
    assert d.isVisible() and d.close_pending is False

    entered=Event()
    def paused(boundary):
        entered.set()
        deadline=time.monotonic()+5
        while time.monotonic()<deadline:
            boundary();time.sleep(.01)
        raise AssertionError('AQ02 close did not request cancellation')
    d.start_task(paused,results.append);wait(entered.is_set)
    d.close();wait(lambda:d.task is None and not d.isVisible())
    assert not results and not d.close_pending
