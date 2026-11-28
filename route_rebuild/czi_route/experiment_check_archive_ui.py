"""Offline review and export of a historical CHECK audit."""

from .ui_text import ui, join_text, diagnostic
from PySide6.QtCore import Qt
from PySide6.QtWidgets import QHeaderView, QHBoxLayout, QVBoxLayout
from .qt_text import QDialog, QFileDialog, QFormLayout, QLabel, QLineEdit, QProgressBar, QTabWidget, QWidget

from . import experiment_check_archive as Archive
from .core import atomic_json
from .experiment_qt import Work, button, table
from .experiment_question_ui import fill
from .learning_ui import NAMES
from .route_layout import fit_available
from .xy_protocol import ADAPTIVE, FIXED

MODES = {'BASE': 'BASE', ADAPTIVE: ui('Адаптивная XY'), FIXED: ui('100 эпох XY')}


def _display(value):
    return '—' if value is None else f'{value:.4f}'


class ArchiveAuditDialog(QDialog):
    def __init__(self, parent):
        super().__init__(parent)
        self.setAttribute(Qt.WA_DeleteOnClose)
        self.setWindowModality(Qt.WindowModal)
        self.setWindowTitle(ui('Историческая сверка CHECK'))
        self.result = None
        self.task = None
        self.editable = True
        self.edit_note = ''
        from .experiment_state import writable
        from .remote_contracts import RemoteError
        if state := (parent.base or {}).get('_composite_state'):
            try:
                writable(state,parent.root)
            except RemoteError as error:
                self.editable = False
                self.edit_note = str(error)
        layout = QVBoxLayout(self)
        description = QLabel(ui('Сверка исходной GT и сохранённых масок. Результат имеет статус исторической проверки.'))
        description.setWordWrap(True)
        layout.addWidget(description)
        form = QFormLayout()
        layout.addLayout(form)
        self.sources = self._path(form, ui('Папка входов и плана CHECK'), 'archiveSources', directory=True)
        self.archive = self._path(form, ui('Папка выборочного возврата'), 'archiveReturn', directory=True)
        self.w = self._path(form, ui('Подготовка W, если TIFF отсутствует'), 'archiveRecovery', directory=False)
        actions = QHBoxLayout()
        layout.addLayout(actions)
        self.start = button(ui('Сверить'), self.audit, actions, 'archiveAudit')
        self.open = button(ui('Открыть сохранённую сверку…'), self.reopen, actions, 'archiveAuditOpen')
        self.save = button(ui('Сохранить сверку…'), self.save_as, actions, 'archiveAuditSave')
        self.remember = button(ui('Учесть в истории CHECK'), self.remember_history, actions, 'archiveAuditRemember')
        self.remember.setToolTip(self.edit_note or ui('Сохранить эти поля как просмотренные в истории эксперимента.'))
        self.stop = button(ui('Остановить'), self.cancel, actions, 'archiveAuditStop')
        actions.addStretch(1)
        self.status = QLabel()
        self.status.setObjectName('archiveAuditStatus')
        self.status.setTextFormat(Qt.PlainText)
        self.status.setWordWrap(True)
        layout.addWidget(self.status)
        self.progress = QProgressBar()
        self.progress.hide()
        layout.addWidget(self.progress)
        self.tabs = QTabWidget()
        layout.addWidget(self.tabs, 1)
        self.summary = table([ui('Канал'), ui('Модель'), ui('Сшивка'), ui('Проверено'), 'AP50', 'AP75', ui('GT с числовым AP')])
        self.summary.setObjectName('archiveAuditSummary')
        self.summary.horizontalHeader().setSectionResizeMode(QHeaderView.Stretch)
        self.tabs.addTab(self.summary, ui('Сводка · среднее по полям'))
        self.rows = table([ui('Поле'), ui('Канал'), ui('Модель'), 'AP50', 'AP75', 'TP / FP / FN (50)',
                           ui('GT / прогноз'), ui('Разделения / слияния'), ui('Состояние')])
        self.rows.setObjectName('archiveAuditRows')
        self.rows.currentCellChanged.connect(self.details)
        self.tabs.addTab(self.rows, ui('Все поля'))
        self.detail = QLabel()
        self.detail.setTextFormat(Qt.PlainText)
        self.detail.setWordWrap(True)
        self.detail.setTextInteractionFlags(Qt.TextSelectableByMouse)
        self.detail.setObjectName('archiveAuditDetail')
        layout.addWidget(self.detail)
        for field in (self.sources, self.archive):
            field.textChanged.connect(self.controls)
        self.controls()
        fit_available(self, 1200, 730)

    def _path(self, form, title, name, *, directory):
        widget = QWidget()
        row = QHBoxLayout(widget)
        row.setContentsMargins(0, 0, 0, 0)
        field = QLineEdit()
        field.setObjectName(name)
        row.addWidget(field, 1)

        def choose():
            path = (QFileDialog.getExistingDirectory(self, title) if directory else
                    QFileDialog.getOpenFileName(self, title, '', 'JSON (*.json)')[0])
            if path:
                field.setText(path)

        button(ui('Выбрать…'), choose, row)
        form.addRow(title, widget)
        return field

    def controls(self):
        idle = self.task is None
        self.start.setEnabled(idle and bool(self.sources.text().strip()) and bool(self.archive.text().strip()))
        self.open.setEnabled(idle)
        self.save.setEnabled(idle and self.result is not None)
        self.remember.setEnabled(idle and self.editable and self.result is not None
                                 and any(row['state']=='MEASURED' for row in self.result['rows']))
        for field in (self.sources, self.archive, self.w):
            field.parentWidget().setEnabled(idle)
        self.stop.setVisible(not idle)

    def run(self, fn, done):
        if self.task:
            return
        task = self.task = Work(fn, self)
        outcome = {}
        self.status.setText(ui('Проверяю сохранённые файлы…'))
        self.progress.setRange(0, 0)
        self.progress.show()
        self.controls()

        def progress(n, total, caption):
            self.progress.setRange(0, total)
            self.progress.setValue(n)
            self.status.setText(ui('{0}/{1} · {2}', (n), (total), (caption)))

        def finish():
            self.task = None
            self.progress.hide()
            try:
                if 'error' in outcome:
                    failure = outcome['error']
                    if isinstance(failure, PermissionError):
                        message = ui('Нет доступа к файлу архива · {0}', (failure.filename))
                    elif isinstance(failure, FileNotFoundError):
                        message = ui('Файл сверки отсутствует · {0}', (failure.filename or failure))
                    else:
                        message = str(failure)
                    self.status.setText(message)
                elif 'result' in outcome:
                    done(outcome['result'])
            except (TypeError, KeyError, ValueError) as error:
                self.clear_result()
                self.status.setText(ui('Не удалось показать сверку · ')+diagnostic(error))
            self.controls()
            task.deleteLater()

        task.progress.connect(progress)
        task.result.connect(lambda value: outcome.update(result=value), Qt.QueuedConnection)
        task.failed.connect(lambda error: outcome.update(error=error), Qt.QueuedConnection)
        task.finished.connect(finish, Qt.QueuedConnection)
        task.start()

    def audit(self):
        sources, archive, w = (edit.text().strip() for edit in (self.sources, self.archive, self.w))
        self.clear_result()
        self.run(lambda boundary, progress: Archive.audit(
            sources, archive, recovery_path=w or None, boundary=boundary, progress=progress), self.render)

    def reopen(self):
        path, _ = QFileDialog.getOpenFileName(self, ui('Открыть историческую сверку'), '', 'JSON (*.json)')
        if path:
            self.clear_result()
            self.run(lambda *_: Archive.read_audit(path), self.render)

    def clear_result(self):
        self.result = None
        self.summary.setRowCount(0)
        self.rows.setRowCount(0)
        self.detail.clear()

    def save_as(self):
        path, _ = QFileDialog.getSaveFileName(self, ui('Сохранить историческую сверку'), 'check-audit.json', 'JSON (*.json)')
        if path:
            value = self.result
            self.run(lambda *_: atomic_json(path, value), lambda _: self.status.setText(ui('Сверка сохранена.')))

    def remember_history(self):
        from .learning_channel_validation import remember_archive

        root, value = self.parent().root, self.result
        self.run(lambda *_: remember_archive(root, value), lambda record: self.status.setText(
            ui('История CHECK обновлена · {0} пар «поле × канал».', (len(record['addresses'])))))

    def render(self, result):
        self.result = result
        rows = result['rows']
        measured = [row for row in rows if row['state'] == 'MEASURED']
        recovered = sum(row['W']['state'] == 'EXACT_ARRAY_RECOVERY' for row in measured)
        verified = sum(row['original_metrics_verified'] for row in measured)
        logits = sum(row.get('XY_logits', {}).get('state') == 'VERIFIED' for row in measured)
        self.status.setText(ui('Проверено {0}/{1} · W восстановлена по содержимому {2} · Сверено с исходным отчётом {3} · XY-логиты сверены {4}/{5}',
                                (len(measured)), (len(rows)), (recovered), (verified), (logits), (len(rows))))
        summaries = []
        for row in result['summaries']:
            ap50, ap75 = (row['metrics'][m] for m in ('AP50', 'AP75'))
            summaries.append((NAMES[row['target']], MODES[row['mode']], row['method'],
                              f"{row['numeric_sources']}/{row['expected_sources']}",
                              _display(ap50['positive_stack_macro']), _display(ap75['positive_stack_macro']),
                              f"{ap50['positive_stack_numeric']}/{row['expected_sources']}"))
        fill(self.summary, summaries)
        records = []
        for row in rows:
            score = row['metrics']
            state = ui('Маска и GT сверены') if score else row['reason']
            cells = ('—',) * 5
            if score:
                ap50, ap75 = (score['metrics'][m] for m in ('AP50', 'AP75'))
                topology = score['topology']
                cells = (_display(ap50['value']), _display(ap75['value']),
                         join_text(' / ', (str(ap50[k]) for k in ('TP', 'FP', 'FN'))),
                         f"{score['N_GT']} / {score['N_pred']}",
                         f"{topology['N_split_GT']} / {topology['N_merge_pred']}")
            records.append((row['scene_id'][:16], NAMES[row['target']], MODES[row['mode']], *cells, state))
        fill(self.rows, records)
        self.rows.resizeColumnsToContents()
        self.rows.clearSelection()
        self.rows.setCurrentCell(-1, -1)
        self.detail.clear()

    def details(self, row, *_):
        if not self.result or not 0 <= row < len(self.result['rows']):
            self.detail.clear()
            return
        entry = self.result['rows'][row]
        text = entry['scene_id'] + ' · ' + entry['method']
        if entry['metrics']:
            text += ui('\nВеса ') + entry['weights_sha256'] + '\nGT ' + entry['GT_sha256']
            z = entry['grid']['source_z']
            origin = (ui('Исходный TIFF') if entry['W']['state'] == 'ORIGINAL_BYTES'
                      else ui('W восстановлена с совпадением хеша массива'))
            text += ui('\nПриобретённый Z {0}–{1} (индексы с 0) · {2}', (z[0]), (z[-1]), (origin))
            logits = entry.get('XY_logits', {})
            state = {'VERIFIED': ui('XY-логиты сверены. P16 в этой сверке не вычислялся.'),
                     'WAIT_INPUT': ui('Ожидаются файлы XY-логитов.'),
                     'ERROR': ui('Ошибка проверки XY-логитов · ') + str(logits.get('reason'))}
            text += '\n' + state.get(logits.get('state'), ui('В объёме отсутствует сохранённая опись XY-логитов.'))
        else:
            text += '\n' + entry['detail']
        self.detail.setText(text)

    def cancel(self):
        if self.task:
            self.task.cancel.set()

    def reject(self):
        if self.task:
            self.cancel()
        else:
            super().reject()
