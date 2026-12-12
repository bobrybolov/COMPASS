"""D02 Qt ownership tests. These are not VNC acceptance."""
import os,tempfile,time,threading,gc,unittest
from pathlib import Path
from unittest.mock import patch
os.environ.setdefault('QT_QPA_PLATFORM','offscreen')
from PySide6.QtCore import QCoreApplication,Qt,QEvent,QThread,QTimer
QCoreApplication.setAttribute(Qt.AA_ShareOpenGLContexts)
from PySide6.QtWidgets import QApplication,QMessageBox
from czi_route.project import Project
from czi_route.gui import RouteWindow
from czi_route.project_workspaces import Workspaces
from czi_route import experiment_manager as M
from czi_route.operation_context import Journal

class ContextUI(unittest.TestCase):
    @classmethod
    def setUpClass(cls):cls.app=QApplication.instance() or QApplication([])
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory();self.root=Path(self.tmp.name);self.exp=self.root/'experiment';M.create(self.exp,'D02 SYN',managed=True)
        self.projects=[]
        for name in ('P1','P2'):
            p=Project(self.root/name,name,name);p.db.execute('INSERT OR REPLACE INTO metadata VALUES(?,?)',('validation_scope','"ENGINEERING_GUI_TEST"'));p.db.commit();pid=p.meta('id');p.close();M.add_project(self.exp,self.root/name,name,environment='SYNTHETIC');self.projects.append(pid)
        old=getattr(self.app,'_compass_workspaces',None)
        if old:old.timer.stop()
        self.router=Workspaces(self.app);self.app._compass_workspaces=self.router;self.router.experiment=self.exp;self.router.registry=M.read(self.exp)
        self.window=RouteWindow(self.root/'P1');self.window.show()
    def wait(self,fn,seconds=15):
        end=time.monotonic()+seconds
        while not fn() and time.monotonic()<end:self.app.processEvents();time.sleep(.01)
        self.assertTrue(fn(),'Qt operation timed out')
    def tearDown(self):
        self.router.timer.stop()
        for w in list(self.router.windows.values()):
            if w.worker:w.worker.cancel.set()
        self.wait(lambda:all(not w.worker and not any(t.isRunning() for t in w.findChildren(QThread)) for w in self.router.windows.values()))
        for w in list(self.router.windows.values()):w.canvas.clear_gesture();w._annotation_unsaved=False
        for w in list(self.app.topLevelWidgets()):
            w.close();w.deleteLater()
        self.app.sendPostedEvents(None,QEvent.DeferredDelete);self.app.processEvents();gc.collect();self.tmp.cleanup()
    def test_late_P1_callback_commits_to_P1_and_not_P2(self):
        gate=threading.Event();p1=self.window;pid=p1.project.meta('id')
        def work(cancel,progress):gate.wait(10);progress(1,1,'SYN result P1');return dict(origin=pid,N=3)
        p1._launch('D02_SCOPE_TEST',{},work,lambda value:p1.project.put('d02_result','current',value))
        p2=self.router.activate(p1,self.root/'P2');self.assertIs(self.router.current,p2);self.assertEqual(p1.project.meta('id'),pid)
        gate.set();self.wait(lambda:p1.worker is None)
        self.assertIsNone(p2.project.get('d02_result','current'))
        with __import__('sqlite3').connect(self.root/'P1/project.sqlite3') as db:self.assertEqual(__import__('json').loads(db.execute("SELECT value FROM records WHERE kind='d02_result'").fetchone()[0])['origin'],pid)
        self.assertEqual(Journal(self.root/'P1').list()[0]['state'],'COMMITTED')
    def test_navigation_state_separate_and_confirmation_can_stay(self):
        p1=self.window;p1._annotation_unsaved=True
        with patch.object(QMessageBox,'exec',return_value=0):self.assertIsNone(self.router.activate(p1,self.root/'P2'))
        self.assertIs(self.router.current,p1);self.assertTrue(p1.project)
        p1._annotation_unsaved=False;p1.navigation.set('last_scene','S001')
        p2=self.router.activate(p1,self.root/'P2');self.assertIsNone(p2.navigation.get('last_scene'))
    def test_switch_does_not_enter_startup_event_loop(self):
        # Pending project callbacks must not run inside construction of the new
        # workspace; the application already completed its one cold startup.
        from czi_route.analysis_report_ui import AnalysisReportPanel
        with patch.object(AnalysisReportPanel,'finish_browser_startup',side_effect=AssertionError('nested startup')):
            p2=self.router.activate(self.window,self.root/'P2')
        self.assertEqual(p2.project.meta('id'),self.projects[1])
    def test_superseded_pending_window_does_not_reappear(self):
        p1=self.window;p2=self.router.activate(p1,self.root/'P2')
        self.assertIsNone(p1.project)
        back=self.router.activate(p2,self.root/'P1');self.assertEqual(back.project.meta('id'),self.projects[0])
        self.wait(lambda:self.router.current is back and back.isVisible())
        for _ in range(5):self.app.processEvents();time.sleep(.01)
        self.assertIs(self.router.current,back)
        self.assertNotIn(str(self.root/'P2'),self.router.windows)
    def test_l06_roster_navigation_is_staged_and_supersedable(self):
        old=self.window
        row=dict(project_id=self.projects[1],scene_id='TRAIN_2',target='DAPI_nucleus',role='TRAIN',label='TRAIN_2')
        self.router.open_training_task(self.root/'P2',row)
        # An immediate return to P1 cancels the unregistered destination.
        self.router.open_training_task(self.root/'P1',dict(row,project_id=self.projects[0]))
        for _ in range(20):self.app.processEvents();time.sleep(.002)
        self.assertIs(self.router.current,old)
        self.assertNotIn(str(self.root/'P2'),self.router.windows)
        self.router.open_training_task(self.root/'P2',row)
        self.wait(lambda:self.router.current is not old and self.router.current.project is not None
                  and getattr(self.router,'_training_navigation',None) is None)
        target=self.router.current
        self.assertEqual(target.project.meta('id'),self.projects[1])
        self.assertEqual(target.tabs.currentIndex(),5)
        self.assertIn('TRAIN_2 / DAPI_nucleus / TRAIN',target.status.text())
        self.assertIsNone(target.editor)
    def test_modal_stay_keeps_pending_geometry_and_save_persists_source(self):
        import numpy as np
        from czi_route.annotation import Annotation
        p1=self.window;p1.editor=Annotation(p1.project,'SYN-task',(1,512,512),{'data_kind':'SYNTHETIC_DEMONSTRATION'})
        p1.render_annotation=lambda:None;p1.object_id.setValue(1)
        p1.tool_combo.setCurrentIndex(p1.tool_combo.findData('contour'))
        points=[(10,10),(10,20),(20,20)]
        p1.canvas._contour=list(points);p1.canvas._draw_path(points,closed=True)
        def modal(text):
            # Exercise a real modal event loop and its real focus transition.
            def choose():
                box=self.app.activeModalWidget()
                for button in box.buttons():
                    if button.text()==text:button.click();return
            QTimer.singleShot(20,choose)
        modal('Остаться');self.assertIsNone(self.router.activate(p1,self.root/'P2'))
        self.assertEqual(p1.canvas._contour,points);self.assertEqual(p1.editor.cursor,0)
        modal('Сохранить и перейти');p2=self.router.activate(p1,self.root/'P2');self.assertIs(self.router.current,p2)
        with Project(self.root/'P1') as reopened:
            editor=Annotation(reopened,'SYN-task',(1,512,512),{'data_kind':'SYNTHETIC_DEMONSTRATION'})
            self.assertGreater(np.count_nonzero(editor.labels==1),0)
    def test_stroke_stops_pointer_on_focus_leave_but_remains_savable(self):
        canvas=self.window.canvas;canvas.set_tool('outline');canvas._stroke=[(1,1),(1,4),(4,4)];canvas._latched=True
        canvas.leaveEvent(QEvent(QEvent.Leave));self.assertFalse(canvas._latched);self.assertEqual(len(canvas._stroke),3)
    def test_close_waits_child_thread_without_destroying_its_project(self):
        from czi_route.adaptive_ui import Task
        p1=self.window;gate=threading.Event();task=Task(lambda:gate.wait(10),p1);task.start()
        p1.close();self.assertIsNotNone(p1.project);self.assertTrue(task.isRunning())
        gate.set();self.wait(lambda:p1.project is None)
    def test_queue_remote_controls_require_fresh_writable_owner_at_call_time(self):
        from types import SimpleNamespace
        from czi_route.operation_queue_ui import remote_control_ready,state_text
        client=SimpleNamespace(online=True,observer=False,readonly=False,expected_server='s',expected_workspace='w')
        row=dict(_client=client,_observed_at=time.time(),server_id='s',workspace_id='w',state='COMMITTED',workflow_state='PAUSED')
        self.assertTrue(remote_control_ready(row));client.observer=True;self.assertFalse(remote_control_ready(row));client.observer=False
        row['_observed_at']-=16;self.assertFalse(remote_control_ready(row));self.assertIn('пауза',state_text(row))
    def test_scoped_cancel_does_not_cancel_other_project(self):
        release=threading.Event();p1=self.window
        def run(cancel,progress):
            while not cancel.is_set() and not release.wait(.01):pass
            return dict(cancelled=cancel.is_set())
        p1._launch('D02_SCOPE_TEST',{},run,lambda v:None)
        p2=self.router.activate(p1,self.root/'P2');p2._launch('D02_SCOPE_TEST',{},run,lambda v:None)
        p1.cancel_work();self.wait(lambda:p1.worker is None);self.assertFalse(p2.worker.cancel.is_set());release.set();self.wait(lambda:p2.worker is None)
    def test_other_experiment_does_not_retarget_current_workspace(self):
        p1=self.window;self.assertEqual(p1.experiment_root,self.exp)
        other=self.root/'other-experiment';M.create(other,'Other SYN',managed=True)
        self.router.set_experiment(other);self.router.registry_changed(M.read(other))
        self.assertEqual(p1.experiment_root,self.exp);self.assertIn('D02 SYN',p1.context_label.text())
        p1._launch('D02_SCOPE_TEST',{},lambda c,p:{'N':1},lambda v:None);self.wait(lambda:p1.worker is None)
        self.assertEqual(p1._operation_context['experiment_id'],M.read(self.exp)['experiment_id'])
    def test_closing_P2_does_not_terminate_hidden_P1(self):
        gate=threading.Event();p1=self.window
        p1._launch('D02_SCOPE_TEST',{},lambda c,p:(gate.wait(10),{'N':1})[1],lambda v:None)
        p2=self.router.activate(p1,self.root/'P2');p2.close();self.app.processEvents()
        self.router.maybe_quit();self.assertIs(self.router.current,p1);self.assertTrue(p1.isVisible());self.assertIsNotNone(p1.worker)
        gate.set();self.wait(lambda:p1.worker is None)
    def test_selected_RAW_keeps_Z_and_writes_arrays_off_the_GUI_thread(self):
        import numpy as np
        from czi_route.core import TARGETS
        w=self.window;scene=dict(id='S',file_id='f',source_sha256='a'*64)
        w.project.put('file','f',{});w.project.put('window','S',dict(source_z=[2,3],metrics={'source_z':list(range(6))}))
        arrays={t:np.arange(96,dtype=np.uint16).reshape(6,4,4) for t in TARGETS};calls=[];save=w.project.save_arrays
        def checked(*args,**kw):calls.append(threading.current_thread());return save(*args,**kw)
        with patch.object(w,'current_scene',return_value=scene),patch.object(w,'_read_arrays',return_value=arrays),patch('czi_route.czi.assert_source'),patch.object(w.project,'save_arrays',side_effect=checked):
            w.load_selected_raw();self.wait(lambda:w.worker is None)
        record=w.project.get('window','S');self.assertEqual(record['source_z'],[2,3]);self.assertTrue(calls);self.assertTrue(all(t is not threading.main_thread() for t in calls))
        loaded=w.project.load_arrays(record['native_cache'])
        for t in TARGETS:np.testing.assert_array_equal(loaded[t],arrays[t])
    def test_prepare_missing_native_cache_is_typed_before_any_job_or_file_read(self):
        from czi_route.core import RouteError
        w=self.window;w.project.put('window','S001',dict(source_z=[2,3]))
        with patch.object(w,'current_scene',return_value=dict(id='S001',file_id='missing-CZI')),patch('czi_route.czi.assert_source',side_effect=AssertionError('Must gate before CZI read')):
            with self.assertRaises(RouteError) as error:w.prepare_scene()
        self.assertEqual(error.exception.code,'NATIVE_CACHE_REQUIRED');self.assertIsNone(w.worker)
        self.assertEqual(Journal(w.project.directory).list(),[])
    def test_foreign_payload_is_saved_but_not_applied(self):
        p1=self.window;calls=[];p1.show_error=lambda e:None
        p1._launch('D02_FOREIGN_TEST',{},lambda c,p:{'project_id':self.projects[1]},calls.append)
        self.wait(lambda:p1.worker is None)
        self.assertEqual(calls,[]);rows=Journal(self.root/'P1').list();self.assertEqual(rows[0]['state'],'FAILED');self.assertTrue(rows[0]['result_available'])
    def test_durable_progress_is_written_off_GUI_and_burst_is_coalesced(self):
        calls=[];save=Journal.update
        def tracked(journal,context,**changes):
            if 'progress' in changes:calls.append(threading.current_thread())
            return save(journal,context,**changes)
        def work(cancel,progress):
            for i in range(1000):progress(i,1000,'SYN burst')
            progress(1000,1000,'SYN finished');return dict(N=1)
        with patch.object(Journal,'update',tracked):
            self.window._launch('D02_PROGRESS_TEST',{},work,lambda v:None);self.wait(lambda:self.window.worker is None)
        self.assertTrue(calls);self.assertTrue(all(t is not threading.main_thread() for t in calls))
        self.assertLess(len(calls),1000);self.assertEqual(Journal(self.root/'P1').list()[0]['progress']['done'],1000)
    def test_shared_queue_keeps_all_rows_with_bounded_pages(self):
        from czi_route.operation_queue_ui import OperationQueue
        from czi_route.operation_context import OperationContext
        queue=OperationQueue(self.router);queue.show();self.wait(lambda:queue.task is None and not queue._drawing);queue.timer.stop()
        rows=[]
        for i in range(97):
            c=OperationContext.create(project_id=self.projects[0],operation='SYN_LIST',input_commit=str(i),authority=dict(id='SYN',epoch=1),source_hash='a'*64)
            rows.append(dict(context=c.to_dict(),project_title='SYN P1',directory=str(self.root/'P1'),location='LOCAL',state='COMMITTED',compute=1,verified=None))
        queue.accept_rows(rows);self.assertEqual(len(queue.rows),97);self.assertEqual(queue.table.rowCount(),60)
        queue.pager.next.click();self.assertEqual(queue.table.rowCount(),37)
        queue.pager.prev.click();self.assertEqual(queue.table.rowCount(),60);queue.close()
    def test_readiness_background_and_prepare_typing(self):
        from czi_route.experiment_manager_ui import Manager
        manager=Manager(experiment=self.exp);manager.show();self.wait(lambda:manager.refresh_task is None)
        self.assertEqual(manager.projects.rowCount(),2);self.assertEqual(manager.ready_table.rowCount(),12)
        self.assertIn('неизвестно',manager.ready_evidence.toPlainText());self.assertLessEqual(manager.minimumSizeHint().width(),1280)
        manager.ready_table.selectRow(3);manager.show_readiness_evidence();evidence=manager.ready_evidence.toPlainText()
        with patch('czi_route.experiment_readiness.snapshot',side_effect=AssertionError('unchanged refresh should use metadata cache')):
            manager.refresh(force=True);self.wait(lambda:manager.refresh_task is None)
            self.assertNotIn('unchanged refresh',manager.status.text())
            self.assertEqual(manager.ready_table.currentRow(),3);self.assertEqual(manager.ready_evidence.toPlainText(),evidence)
    def test_main_window_fits_1280_and_training_navigation_is_project_scoped(self):
        p1=self.window;p1.resize(1250,850);self.app.processEvents()
        self.assertLessEqual(p1.minimumSizeHint().width(),1250)
        p1.tabs.setCurrentIndex(7);p1.finetune_page.content.setCurrentWidget(p1.finetune_page.synthetic)
        p2=self.router.activate(p1,self.root/'P2');self.assertNotEqual(p2.finetune_page.content.currentIndex(),4)
        back=self.router.activate(p2,self.root/'P1');self.assertEqual(back.finetune_page.content.currentIndex(),4)

    def test_experiment_button_restores_minimized_manager(self):
        manager=self.router.manager_for(self.window,self.exp);self.wait(lambda:manager.refresh_task is None)
        manager.showMinimized();self.app.processEvents();self.assertTrue(manager.isMinimized())
        again=self.router.manager_for(self.window,self.exp);self.app.processEvents()
        self.assertIs(again,manager);self.assertFalse(manager.isMinimized());self.assertTrue(manager.isVisible())
        manager.timer.stop();self.wait(lambda:manager.refresh_task is None);manager.close()

if __name__=='__main__':unittest.main()
