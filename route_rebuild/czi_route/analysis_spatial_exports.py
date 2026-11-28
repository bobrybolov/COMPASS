"""Actual local Plotly panels to PDF/SVG; Qt rendering lives in its own process."""
from __future__ import annotations

import os
import json
import subprocess
import sys
import time
import uuid
from pathlib import Path

from .analysis_contracts import *
from .analysis_spatial_contracts import validate_result


def export_svg(root, destination, payload):
    from .analysis_report_exports import svg_bytes
    root, destination = Path(root), Path(destination)
    p, r = validate_result(root)
    require(not destination.exists() and payload['selection']['query']['plan_id'] == p['id'],
            'SPATIAL_FIGURE_CHANGED', 'Панель другого плана или файл уже существует.')
    data = svg_bytes(payload['data'])
    job = root/'exports'/uuid.uuid4().hex; job.mkdir(parents=True)
    atomic_bytes(job/'figure.svg', data)
    value = sealed(dict(schema='compass.analysis-spatial-figure/1', format='SVG',
        plan_id=p['id'], result_id=r['id'], figure_sha256=file_hash(job/'figure.svg'),
        actual_panel=payload['selection'], no_measurements_run=True))
    atomic_json(job/'selection.json', value)
    commit(job, ['figure.svg', 'selection.json'], binding=dict(result_id=r['id']), kind='SPATIAL_FIGURE')
    atomic_bytes(destination, data); atomic_json(destination.with_suffix('.svg.query.json'), value)
    return dict(path=str(destination), **value)


def export_pdf(root, destination, *, boundary=lambda: None):
    from .analysis_spatial_report import create_report
    root = Path(root); destination = Path(destination)
    require(not destination.exists(), 'SPATIAL_EXPORT_EXISTS', 'PDF уже существует.')
    p, r = validate_result(root); create_report(root, boundary=boundary)
    job = root/'exports'/uuid.uuid4().hex; job.mkdir(parents=True)
    env = dict(os.environ, QT_QPA_PLATFORM='offscreen', QT_QUICK_BACKEND='software',
               QTWEBENGINE_CHROMIUM_FLAGS='--disable-gpu',
               PYTHONPATH=str(Path(__file__).resolve().parent.parent), PYTHONDONTWRITEBYTECODE='1')
    require(os.getuid() != 0, 'SPATIAL_PDF_USER', 'Запустите экспорт PDF от обычного пользователя Ubuntu.')
    with (job/'render.log').open('wb') as stream:
        process = subprocess.Popen([sys.executable, '-B', '-m', __name__, str(root/'report/print.html'), str(job)],
                                   env=env, stdout=stream, stderr=stream)
        started = time.monotonic()
        try:
            while process.poll() is None:
                boundary(); require(time.monotonic()-started < 180, 'SPATIAL_PDF_TIMEOUT', 'Печать не завершилась.')
                time.sleep(.1)
            require(process.returncode == 0 and (job/'COMPLETE.json').is_file(), 'SPATIAL_PDF', 'Локальный renderer не завершил PDF.')
            pdf = job/'analysis.pdf'
            require(pdf.is_file() and pdf.read_bytes().startswith(b'%PDF-'), 'SPATIAL_PDF', 'Нет проверенного PDF.')
            value = sealed(dict(schema='compass.analysis-spatial-figure/1', format='PDF',
                plan_id=p['id'], result_id=r['id'], profile='ALL_FIELD_OVERVIEW_FULL_TECHNICAL_APPENDIX',
                input_HTML_sha256=file_hash(root/'report/print.html'), pdf_sha256=file_hash(pdf),
                selector_independent=True, scenes=len(p['scene_ids']), units=len(p['roster'])))
            atomic_json(job/'selection.json', value)
            commit(job, ['analysis.pdf', 'selection.json', 'COMPLETE.json'], binding=dict(result_id=r['id']), kind='SPATIAL_FIGURE')
            atomic_bytes(destination, pdf.read_bytes()); atomic_json(destination.with_suffix('.pdf.query.json'), value)
            return dict(path=str(destination), **value)
        finally:
            if process.poll() is None:
                process.terminate()
                try: process.wait(timeout=5)
                except subprocess.TimeoutExpired: process.kill(); process.wait()


def render(html_path, job):
    import ctypes
    import signal
    from PySide6.QtCore import QCoreApplication, QTimer, QUrl, QMarginsF, Qt
    QCoreApplication.setAttribute(Qt.AA_ShareOpenGLContexts)
    from PySide6.QtGui import QPageLayout, QPageSize
    from PySide6.QtWidgets import QApplication
    from PySide6.QtWebEngineWidgets import QWebEngineView
    parent = os.getppid()
    if sys.platform.startswith('linux'):
        require(ctypes.CDLL(None).prctl(1, signal.SIGTERM) == 0 and os.getppid() == parent,
                'SPATIAL_PDF_OWNER', 'Владелец печати завершился.')
    app = QApplication([]); view = QWebEngineView(); view.resize(1320, 900)
    # File-only document plus the existing network-blocking profile.
    from PySide6.QtWebEngineCore import QWebEnginePage, QWebEngineUrlRequestInterceptor
    class Offline(QWebEngineUrlRequestInterceptor):
        def interceptRequest(self, info):
            if info.requestUrl().scheme() not in ('file', 'data', 'qrc', 'about'): info.block(True)
    class PrintPage(QWebEnginePage):
        def javaScriptConsoleMessage(self, level, message, line, source):
            print(str(level), message, line, flush=True)
    page = PrintPage(view); interceptor = Offline(page)
    page.profile().setUrlRequestInterceptor(interceptor); view.setPage(page)
    timer = QTimer(); timer.setInterval(300); printing = pending = False; started = time.monotonic()
    def ready(value):
        nonlocal printing, pending
        pending = False
        state = json.loads(value) if value else {}
        if state.get('error'):
            print(state['error'], flush=True); app.exit(1)
        elif state.get('ready') and not printing:
            printing = True; timer.stop()
            page.printToPdf(str(Path(job)/'analysis.pdf'),
                QPageLayout(QPageSize(QPageSize.A4), QPageLayout.Landscape,
                            QMarginsF(10, 10, 10, 10), QPageLayout.Millimeter))
    def poll():
        nonlocal pending
        if time.monotonic()-started > 160: app.exit(1); return
        if not pending:
            pending = True
            page.runJavaScript('JSON.stringify({ready:window.compassSpatialPrintReady===true,'
                               'error:window.compassSpatialPrintError||null})', ready)
    timer.timeout.connect(poll)
    def finished(path, success):
        if success:
            atomic_json(Path(job)/'COMPLETE.json', dict(state='COMPLETE', rendered_HTML=str(html_path),
                        page_size='A4_LANDSCAPE_10MM', selector_independent=True))
        app.exit(0 if success else 1)
    page.pdfPrintingFinished.connect(finished)
    def loaded(success):
        print('LOAD_FINISHED', success, flush=True)
        if success: timer.start()
        else: app.exit(1)
    view.loadFinished.connect(loaded)
    # Realize the view on the offscreen QPA surface so QtWebEngine can finish
    # the paint/print lifecycle. A never-shown view can remain throttled.
    QTimer.singleShot(165000, lambda: app.exit(1))
    view.load(QUrl.fromLocalFile(str(Path(html_path).resolve()))); view.show()
    code = app.exec(); view.close(); raise SystemExit(code)


if __name__ == '__main__':
    require(len(sys.argv) == 3, 'SPATIAL_PDF', 'Нужен документ и папка результата.')
    render(sys.argv[1], sys.argv[2])
