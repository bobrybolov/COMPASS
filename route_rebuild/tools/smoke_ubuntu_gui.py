"""Exercise the installed COMPASS entry point on an isolated Ubuntu X11 display."""

from ctypes import CDLL
from pathlib import Path
import subprocess
import sys
import sysconfig
from tempfile import TemporaryDirectory
import time

from PySide6.QtCore import QLibraryInfo
import czi_route
from czi_route.core import TARGETS
from czi_route.project import Project


def visible_window(process, timeout=180):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if process.poll() is not None:
            raise RuntimeError(f"COMPASS exited with {process.returncode} before displaying the project")
        found = subprocess.run(
            ["xdotool", "search", "--onlyvisible", "--all", "--pid", str(process.pid), "--name", "^Confocal COMPASS"],
            capture_output=True, text=True,
        )
        if found.returncode == 0:
            return found.stdout.splitlines()[0]
        if found.returncode != 1:
            raise RuntimeError(found.stderr.strip() or "X11 window search failed")
        time.sleep(0.2)
    raise TimeoutError("COMPASS did not display its main window")


def open_then_close(option, directory):
    executable = Path(sys.executable).with_name("compass")
    with subprocess.Popen([executable, option, directory], cwd=directory.parent) as process:
        try:
            window = visible_window(process)
            title = subprocess.check_output(["xdotool", "getwindowname", window], text=True).strip()
            subprocess.run(["wmctrl", "-ic", hex(int(window))], check=True)
            if process.wait(timeout=30) != 0:
                raise RuntimeError(f"COMPASS exited with {process.returncode} after the close request")
        finally:
            if process.poll() is None:
                process.kill()
    return title


def verify_project(directory, window_title):
    with Project(directory) as project:
        if project.setting("data_kind") != "SYNTHETIC_DEMONSTRATION" or project.meta("title") not in window_title:
            raise RuntimeError("The displayed window does not match the synthetic project")
        scenes = project.list("scene")
        tasks = project.list("annotation_task")
        expected = {(scene["id"], target) for scene in scenes for target in TARGETS}
        actual = {(task["scene_key"], task["target"]) for task in tasks}
        if len(scenes) != 6 or len(tasks) != len(expected) or actual != expected:
            raise RuntimeError(f"Incomplete synthetic project: {len(scenes)} scenes and {len(tasks)} tasks")
        return project.meta("id")


def main():
    package = Path(czi_route.__file__).resolve().parent
    if not package.is_relative_to(Path(sysconfig.get_path("purelib")).resolve()):
        raise RuntimeError(f"Expected the installed COMPASS package, found {package}")
    for language in ("ru", "en"):
        if not (package / "translations" / f"compass_{language}.qm").is_file():
            raise RuntimeError(f"The installed wheel lacks the {language} translation catalog")
    # Report the native library name if Qt's X11 plugin cannot load.
    plugins = Path(QLibraryInfo.path(QLibraryInfo.LibraryPath.PluginsPath))
    CDLL(str(plugins / "platforms" / "libqxcb.so"))

    with TemporaryDirectory(prefix="compass-synthetic-") as work, subprocess.Popen(["openbox", "--sm-disable"]) as wm:
        try:
            project = Path(work) / "project"
            first = verify_project(project, open_then_close("--demo", project))
            second = verify_project(project, open_then_close("--project", project))
            if not first or first != second:
                raise RuntimeError("Reopening did not preserve the synthetic project identity")
            print("COMPASS displayed, closed and reopened the same synthetic project with six scenes and three channels.")
        finally:
            wm.terminate()


if __name__ == "__main__":
    main()
