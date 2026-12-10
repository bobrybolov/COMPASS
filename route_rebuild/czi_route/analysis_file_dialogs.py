"""Local initial location for Analysis pickers, without remote icon lookups."""

from .ui_text import ui
import os,pwd
from pathlib import Path
from .qt_text import QFileDialog, QDialog, display


def initial_path(initial=None):
    # cwd may be a large shared 9p/SSH directory. Do not enumerate it merely
    # because an export or profile picker has opened.
    return str(initial if initial else Path(pwd.getpwuid(os.getuid()).pw_dir))


def options():
    return QFileDialog.DontUseNativeDialog|QFileDialog.DontUseCustomDirectoryIcons


def directory(parent,title,initial=None):
    return choose(parent,title,initial,kind='DIRECTORY')[0]


def open_file(parent,title,initial=None,filter_=''):
    return choose(parent,title,initial,filter_=filter_,kind='OPEN')


def save_file(parent,title,initial=None,filter_=''):
    return choose(parent,title,initial,filter_=filter_,kind='SAVE')


def choose(parent,title,initial,*,filter_='',kind):
    path=Path(initial_path(initial));file_hint=kind!='DIRECTORY' and (path.suffix.lower() in ('.json','.zip','.pt','.py') or path.name in ('python','python3','python3.12'))
    # Supplying the directory *at construction* matters: an empty-directory
    # constructor can enumerate the inherited shared cwd before setDirectory.
    dialog=QFileDialog(parent,display(title),str(path.parent if file_hint else path),display(filter_))
    dialog.setOptions(options())
    dialog.setFileMode(QFileDialog.Directory if kind=='DIRECTORY' else QFileDialog.ExistingFile if kind=='OPEN' else QFileDialog.AnyFile)
    dialog.setAcceptMode(QFileDialog.AcceptSave if kind=='SAVE' else QFileDialog.AcceptOpen)
    if kind=='DIRECTORY':dialog.setOption(QFileDialog.ShowDirsOnly,True)
    if file_hint:dialog.selectFile(path.name)
    dialog.setLabelText(QFileDialog.Accept,display(ui('Сохранить') if kind=='SAVE' else ui('Выбрать папку') if kind=='DIRECTORY' else ui('Открыть')))
    dialog.setLabelText(QFileDialog.Reject,display(ui('Отмена')))
    accepted=dialog.exec()==QDialog.Accepted;selected=dialog.selectedFiles();name_filter=dialog.selectedNameFilter();dialog.deleteLater()
    for source,caption in zip(str(filter_).split(';;'),display(filter_).split(';;')):
        if name_filter==caption:
            name_filter=source;break
    return (selected[0] if accepted and selected else '',name_filter)
