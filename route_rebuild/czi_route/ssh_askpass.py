"""OpenSSH askpass: the secret goes only to OpenSSH's private stdout pipe."""

from .ui_text import ui
import sys


def main():
    from PySide6.QtWidgets import QApplication
    from .qt_text import QInputDialog, QLineEdit
    from PySide6.QtCore import Qt
    app = QApplication([])
    prompt = sys.argv[1] if len(sys.argv) > 1 else ''
    key = 'passphrase' in prompt.lower()
    text = (ui('Введите парольную фразу локального SSH-ключа.\nОна не сохраняется в COMPASS.') if key else
            ui('Введите пароль сервера для однократного добавления открытого ключа.\nОн не сохраняется в COMPASS.'))
    if 'same passphrase again' in prompt.lower():
        text = ui('Повторите парольную фразу нового SSH-ключа.')
    elif 'bad passphrase' in prompt.lower() or 'try again' in prompt.lower():
        text = ui('Парольная фраза не подошла. Введите её ещё раз.')
    dialog = QInputDialog()
    dialog.setWindowTitle(ui('COMPASS · Разблокировать ключ') if key else ui('COMPASS · Разрешить SSH-доступ'))
    dialog.setLabelText(text)
    dialog.setTextEchoMode(QLineEdit.Password)
    dialog.setWindowFlag(Qt.WindowStaysOnTopHint, True)
    dialog.setOkButtonText(ui('Продолжить')); dialog.setCancelButtonText(ui('Отмена'))
    if dialog.exec() != QInputDialog.Accepted:
        return 1
    sys.stdout.write(dialog.textValue() + '\n'); sys.stdout.flush()
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
