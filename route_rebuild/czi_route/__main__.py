from __future__ import annotations

import argparse
import os
from pathlib import Path


def main():
    from . import __version__
    from .desktop_entry import DESKTOP_ID, desktop_id
    parser = argparse.ArgumentParser(description="CZI63x: данные → рейтинг → окно → выборка → аннотация")
    parser.add_argument('--version',action='version',version='COMPASS '+__version__)
    parser.add_argument("--project", type=Path)
    parser.add_argument('--experiment',type=Path,help='Открыть менеджер живых проектов эксперимента')
    parser.add_argument('--remote-profile',type=Path,help='Профиль выбранного сервера; автоматического запуска jobs нет')
    parser.add_argument("--demo", type=Path, help="Создать явно искусственный демонстрационный проект")
    parser.add_argument("--desktop-id", type=desktop_id, default=DESKTOP_ID)
    arguments = parser.parse_args()
    os.environ.setdefault("QT_API", "pyside6")
    os.environ.setdefault("OMP_NUM_THREADS", "1")
    os.environ.setdefault("OPENBLAS_NUM_THREADS", "1")
    os.environ.setdefault("QTWEBENGINE_CHROMIUM_FLAGS", "--disable-gpu")
    os.environ.setdefault("QT_QUICK_BACKEND", "software")
    from PySide6.QtCore import QCoreApplication,Qt
    QCoreApplication.setAttribute(Qt.AA_ShareOpenGLContexts)
    from PySide6.QtWidgets import QApplication
    from .branding import apply_application_brand
    from .gui import RouteWindow
    if arguments.demo:
        from .demo import build_demo
        build_demo(arguments.demo)
        arguments.project = arguments.demo
    app = QApplication.instance() or QApplication(["compass", "-name", arguments.desktop_id])
    apply_application_brand(app, arguments.desktop_id)
    from .ui_language import application_language
    application_language()
    window = RouteWindow(arguments.project,remote_profile=arguments.remote_profile)
    window.show()
    if arguments.experiment or not arguments.project and not arguments.remote_profile:
        from PySide6.QtCore import QTimer
        QTimer.singleShot(0,lambda:window.open_experiment_manager(experiment=arguments.experiment))
    result=app.exec()
    # Destroy Python-owned windows while QApplication and its font engines
    # are still alive, including hidden experiment/model dialogs.
    window.deleteLater()
    from PySide6.QtCore import QCoreApplication,QEvent
    QCoreApplication.sendPostedEvents(None,QEvent.DeferredDelete)
    return result


if __name__ == "__main__":
    raise SystemExit(main())
