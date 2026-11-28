"""Four-step Ubuntu GUI for one SSH server. Jobs remain outside this wizard."""
from __future__ import annotations

from .ui_text import ui

from pathlib import Path

from PySide6.QtCore import QThread, Signal, Qt
from PySide6.QtWidgets import QApplication, QHBoxLayout, QVBoxLayout
from .qt_text import QCheckBox, QComboBox, QFileDialog, QFormLayout, QLabel, QLineEdit, QMessageBox, QPlainTextEdit, QPushButton, QSpinBox, QWizard, QWizardPage, QWidget

from .remote_client import Client
from .remote_connection import Tunnel
from .remote_contracts import RemoteError, require
from .server_setup import AGENT, SetupSession, existing_keys, parse_address, public_key, save_profile


class SetupTask(QThread):
    succeeded = Signal(object)
    failed = Signal(object)

    def __init__(self, function, parent):
        super().__init__(parent)
        self.function = function

    def run(self):
        try:
            self.succeeded.emit(self.function())
        except Exception as error:
            self.failed.emit(error)


class Step(QWizardPage):
    def __init__(self, title, complete, parent):
        super().__init__(parent)
        self.setTitle(title)
        self.complete = complete
        self.box = QVBoxLayout(self)

    def isComplete(self):
        return not self.wizard().task and self.complete()


def note(layout, text):
    label = QLabel(text)
    label.setWordWrap(True)
    label.setTextInteractionFlags(Qt.TextSelectableByMouse)
    layout.addWidget(label)
    return label


class AddServerWizard(QWizard):
    def __init__(self, parent=None):
        super().__init__(parent)
        self.setWindowTitle(ui('COMPASS · Добавить сервер'))
        self.resize(820, 650)
        self.setWizardStyle(QWizard.ModernStyle)
        self.setButtonText(QWizard.BackButton, ui('Назад'))
        self.setButtonText(QWizard.NextButton, ui('Далее'))
        self.setButtonText(QWizard.FinishButton, ui('Сохранить сервер'))
        self.setButtonText(QWizard.CancelButton, ui('Отмена'))
        self.session = SetupSession()
        self.task = None
        self.closing = False
        self.ssh = None
        self.verified = False
        self.descriptor = None
        self.snapshot = None
        self.profile_path = None
        self.profile = None
        self.controls = []
        self.pages = []
        self._address_page()
        self._key_page()
        self._access_page()
        self._compass_page()
        self.message = QLabel(ui('Настройка подключения не запускает обучение и не обновляет сервер.'))
        self.message.setWordWrap(True)
        self.message.setStyleSheet('padding:8px;background:#eef3fa;color:#203955')
        self.pages[0].box.insertWidget(0,self.message)
        self.currentIdChanged.connect(self.enter_page)
        self.finished.connect(lambda _: self.session.close())
        QApplication.instance().aboutToQuit.connect(AGENT.close)

    def step(self, title, complete):
        value = Step(title, complete, self)
        self.pages.append(value)
        self.addPage(value)
        return value

    def _address_page(self):
        p = self.step(ui('1 · Адрес сервера'), self.address_complete)
        p.setSubTitle(ui('Вставьте адрес из панели аренды. Имя поможет найти сервер при следующем подключении.'))
        form = QFormLayout()
        self.name = QLineEdit(); self.name.setPlaceholderText(ui('Например: GPU для дообучения'))
        self.address = QLineEdit(); self.address.setPlaceholderText('ssh root@server.example')
        self.ssh_port = QSpinBox(); self.ssh_port.setRange(1, 65535); self.ssh_port.setValue(22)
        form.addRow(ui('Название'), self.name); form.addRow(ui('Адрес SSH'), self.address); form.addRow(ui('Порт SSH'), self.ssh_port)
        p.box.addLayout(form)
        note(p.box, ui('Можно вставить user@server, IP-адрес или ssh -p 2222 user@server.'))
        note(p.box, ui('Ключ и настройки будут сохранены в Ubuntu, где работает этот COMPASS.'))
        p.box.addStretch()
        self.address.textChanged.connect(lambda: self.invalidate(address=True))
        self.ssh_port.valueChanged.connect(lambda: self.invalidate(address=True))
        self.controls += [self.address, self.name, self.ssh_port]

    def address_complete(self):
        try:
            parse_address(self.address.text(), self.ssh_port.value())
            return True
        except RemoteError:
            return False

    def _key_page(self):
        p = self.step(ui('2 · Ключ доступа в Ubuntu'), self.key_complete)
        p.setSubTitle(ui('Выберите существующий ключ или создайте отдельный ключ COMPASS.'))
        self.keys = QComboBox(); self.keys.setEditable(True)
        for path in existing_keys():
            self.keys.addItem(str(path))
        row = QHBoxLayout(); row.addWidget(self.keys, 1)
        self.choose_key = QPushButton(ui('Выбрать…')); row.addWidget(self.choose_key); p.box.addLayout(row)
        row = QHBoxLayout()
        self.create_key = QPushButton(ui('Создать ключ COMPASS'))
        self.unlock_key = QPushButton(ui('Разблокировать ключ'))
        row.addWidget(self.create_key); row.addWidget(self.unlock_key); p.box.addLayout(row)
        self.key_note = note(p.box, ui('Закрытая часть остаётся в Ubuntu. На сервер добавляется только открытая часть .pub.'))
        note(p.box, ui('Если ключ защищён парольной фразой, появится отдельное окно ввода. Разблокированный ключ используется через SSH-agent в этом сеансе.'))
        note(p.box, ui('Ключ, сохранённый на Mac, автоматически в Ubuntu недоступен.'))
        p.box.addStretch()
        self.choose_key.clicked.connect(self.browse_key)
        self.create_key.clicked.connect(self.generate_key)
        self.unlock_key.clicked.connect(self.unlock)
        self.keys.currentTextChanged.connect(lambda: self.invalidate())
        self.controls += [self.keys, self.choose_key, self.create_key, self.unlock_key]

    def key_path(self):
        value = self.keys.currentText().strip()
        return Path(value).expanduser()

    def key_complete(self):
        try:
            path = self.key_path()
            require(path.is_file() and not path.name.endswith('.pub'))
            public_key(path)
            return True
        except (OSError, RemoteError, ValueError):
            return False

    def browse_key(self):
        path, _ = QFileDialog.getOpenFileName(self, ui('Закрытый SSH-ключ в Ubuntu'), str(Path.home() / '.ssh'))
        if path:
            self.keys.setEditText(path)

    def generate_key(self):
        self.run(self.session.create_key, lambda path: (self.keys.setEditText(str(path)),
            self.key_note.setText(ui('Ключ создан в Ubuntu: ') + str(path))), ui('Создание ключа · ответьте в отдельном окне'))

    def unlock(self):
        if not self.key_complete():
            self.show_error(RemoteError('SSH_PUBLIC_KEY', ui('Выберите закрытый ключ с соответствующим файлом .pub.')))
            return
        path = self.key_path()
        self.run(lambda: self.session.unlock(path), lambda _: self.key_note.setText(ui('Ключ разблокирован для текущего сеанса Ubuntu.')),
                 ui('Разблокировка ключа · ответьте в отдельном окне'))

    def _access_page(self):
        p = self.step(ui('3 · Подлинность сервера и вход по ключу'), lambda: self.verified)
        p.setSubTitle(ui('Сначала сверьте отпечаток сервера с панелью провайдера, затем проверьте вход.'))
        self.scan_host = QPushButton(ui('Получить отпечаток сервера')); p.box.addWidget(self.scan_host)
        self.host_keys = QComboBox(); p.box.addWidget(self.host_keys)
        self.host_fingerprint = QLineEdit(); self.host_fingerprint.setReadOnly(True)
        p.box.addWidget(self.host_fingerprint)
        self.trust = QCheckBox(ui('Отпечаток совпадает со значением в панели или консоли провайдера'))
        p.box.addWidget(self.trust)
        row = QHBoxLayout()
        self.verify_key = QPushButton(ui('Проверить вход по ключу'))
        self.install_key = QPushButton(ui('Добавить открытый ключ на сервер…'))
        row.addWidget(self.verify_key); row.addWidget(self.install_key); p.box.addLayout(row)
        self.copy_key = QPushButton(ui('Скопировать открытый ключ')); p.box.addWidget(self.copy_key)
        self.access_note = note(p.box, ui('Если открытый ключ уже добавлен, достаточно проверки входа. При первом добавлении может один раз потребоваться пароль сервера.'))
        note(p.box, ui('Если вход по паролю запрещён, добавьте скопированный открытый ключ через панель провайдера и повторите проверку.'))
        p.box.addStretch()
        self.scan_host.clicked.connect(self.scan)
        self.host_keys.currentIndexChanged.connect(self.selected_host_key)
        self.trust.toggled.connect(lambda: self.invalidate())
        self.verify_key.clicked.connect(self.verify)
        self.install_key.clicked.connect(self.install)
        self.copy_key.clicked.connect(self.copy_public)
        self.controls += [self.scan_host, self.host_keys, self.trust, self.verify_key, self.install_key, self.copy_key]

    def scan(self):
        address = parse_address(self.address.text(), self.ssh_port.value())
        def accepted(values):
            self.trust.setChecked(False)
            self.host_keys.clear()
            for value in sorted(values, key=lambda x: x['algorithm'] != 'ssh-ed25519'):
                self.host_keys.addItem(value['algorithm'], value)
            self.selected_host_key()
            self.access_note.setText(ui('Отпечаток получен по сети. Сверьте его с независимым значением в панели провайдера.'))
        self.run(lambda: self.session.scan(address), accepted, ui('Получение открытого ключа сервера…'))

    def selected_host_key(self):
        value = self.host_keys.currentData()
        self.host_fingerprint.setText(value['fingerprint'] if value else '')
        self.trust.setChecked(False)
        self.invalidate()

    def pinned_profile(self):
        require(self.trust.isChecked() and self.host_keys.currentData(), 'HOST_KEY_REQUIRED', ui('Получите и сверьте отпечаток сервера.'))
        require(self.key_complete(), 'SSH_PUBLIC_KEY', ui('Выберите локальный SSH-ключ.'))
        address = parse_address(self.address.text(), self.ssh_port.value())
        return dict(self.session.pin(address, self.host_keys.currentData(), self.host_fingerprint.text()),
                    identity_file=str(self.key_path()))

    def verify(self):
        try:
            ssh = self.pinned_profile()
        except Exception as error:
            self.show_error(error); return
        def accepted(_):
            self.ssh = ssh; self.verified = True
            self.access_note.setText(ui('SSH: вход по ключу подтверждён. Пароль сервера для повторных подключений не нужен.'))
        self.run(lambda: self.session.verify_ssh(ssh), accepted, ui('Проверка входа без пароля сервера…'))

    def install(self):
        try:
            ssh = self.pinned_profile()
        except Exception as error:
            self.show_error(error); return
        if QMessageBox.question(self, ui('Добавить открытый ключ'),
                ui('На выбранном сервере будет добавлена только открытая часть ключа. Существующие ключи сохранятся.\n'
                'При необходимости OpenSSH запросит пароль сервера в отдельном окне. Продолжить?'),
                QMessageBox.Yes | QMessageBox.No, QMessageBox.No) != QMessageBox.Yes:
            return
        def accepted(_):
            self.ssh = ssh; self.verified = True
            self.access_note.setText(ui('Открытый ключ добавлен. Повторный вход по ключу без пароля сервера подтверждён.'))
        self.run(lambda: self.session.install_public_key(ssh), accepted, ui('Добавление открытого ключа · ответьте в отдельном окне'))

    def copy_public(self):
        try:
            QApplication.clipboard().setText(public_key(self.key_path()).strip())
            self.access_note.setText(ui('Открытый ключ скопирован. Добавьте его в панели провайдера и проверьте вход.'))
        except Exception as error:
            self.show_error(error)

    def _compass_page(self):
        p = self.step(ui('4 · Подключение COMPASS'), self.compass_complete)
        p.setSubTitle(ui('SSH-доступ и доступ к COMPASS проверяются отдельно. Эта проверка не изменяет задания сервера.'))
        self.discover_button = QPushButton(ui('Найти COMPASS на сервере')); p.box.addWidget(self.discover_button)
        self.workspaces = QComboBox(); p.box.addWidget(self.workspaces)
        self.check_compass = QPushButton(ui('Проверить выбранный COMPASS')); p.box.addWidget(self.check_compass)
        self.app_note = note(p.box, ui('Проверка COMPASS ещё не выполнена.'))
        self.bind = QCheckBox(ui('Использовать проверенный сервер и эту рабочую область')); p.box.addWidget(self.bind)
        self.ssh_only = QCheckBox(ui('Сохранить только SSH-доступ; подключить COMPASS позже')); p.box.addWidget(self.ssh_only)
        self.extra = QPushButton(ui('Дополнительные настройки / прежняя версия сервера')); p.box.addWidget(self.extra)
        self.extra_panel = QWidget(); form = QFormLayout(self.extra_panel); self.extra_panel.hide()
        self.workspace = QLineEdit(); self.workspace.setPlaceholderText('/srv/compass/workspace')
        self.api_port = QSpinBox(); self.api_port.setRange(1, 65535); self.api_port.setValue(8765)
        form.addRow(ui('Рабочая папка на сервере'), self.workspace); form.addRow(ui('Порт COMPASS'), self.api_port)
        p.box.addWidget(self.extra_panel)
        note(p.box, ui('Для сервера прежней версии можно указать его рабочую папку. Мастер прочитает настройки по SSH. Обновление сервера не выполняется.'))
        p.box.addStretch()
        self.extra.clicked.connect(lambda: self.extra_panel.setVisible(not self.extra_panel.isVisible()))
        self.discover_button.clicked.connect(self.discover)
        self.check_compass.clicked.connect(self.verify_compass)
        self.workspaces.currentIndexChanged.connect(self.invalidate_compass)
        self.workspace.textChanged.connect(self.invalidate_discovery)
        self.api_port.valueChanged.connect(self.invalidate_discovery)
        self.bind.toggled.connect(self.changed)
        self.ssh_only.toggled.connect(self.changed)
        self.controls += [self.discover_button, self.workspaces, self.check_compass, self.bind, self.ssh_only,
                          self.workspace, self.api_port, self.extra]

    def compass_complete(self):
        return self.verified and (self.ssh_only.isChecked() or bool(self.snapshot and self.bind.isChecked()))

    def invalidate_compass(self):
        self.descriptor = None; self.snapshot = None
        self.bind.setChecked(False)
        self.app_note.setText(ui('COMPASS: проверка ещё не выполнена.'))
        self.changed()

    def invalidate_discovery(self):
        self.workspaces.clear()
        self.invalidate_compass()

    def discover(self):
        if not self.verified:
            return
        ssh = dict(self.ssh, api_port=self.api_port.value())
        workspace = self.workspace.text().strip()
        def accepted(values):
            self.workspaces.clear()
            for value in values:
                title = value.get('workspace', value['workspace_id']) + ' · ' + str(value['api_port'])
                self.workspaces.addItem(title, value)
            if not values:
                self.app_note.setText(ui('SSH доступен. COMPASS не найден. Для прежней версии укажите рабочую папку в дополнительных настройках либо сохраните только SSH.'))
            elif len(values) == 1:
                self.app_note.setText(ui('Настройки найдены. Нажмите «Проверить выбранный COMPASS».'))
            else:
                self.workspaces.setCurrentIndex(-1)
                self.app_note.setText(ui('Найдено несколько рабочих областей. Явно выберите нужную и проверьте её.'))
        self.run(lambda: self.session.discover(ssh, workspace), accepted, ui('Чтение настроек COMPASS через SSH…'))

    def verify_compass(self):
        descriptor = self.workspaces.currentData()
        if not descriptor:
            self.show_error(RemoteError('SERVER_DISCOVERY', ui('Сначала найдите и выберите рабочую область COMPASS.'))); return
        ssh = dict(self.ssh, api_port=descriptor['api_port'])
        def work():
            tunnel = Tunnel(ssh, self.session.directory / 'tunnel.log')
            try:
                url = tunnel.start()
                client = Client(url, descriptor['token'], self.session.directory / 'cache',
                                expected_server=descriptor['server_id'], expected_workspace=descriptor['workspace_id'])
                return client.connect()
            finally:
                tunnel.close()
        def accepted(snapshot):
            self.descriptor = descriptor; self.snapshot = snapshot
            self.app_note.setText(ui('SSH: доступен. COMPASS: доступен. Версии совместимы.\n'
                                 'Сервер: ') + snapshot['server_id'] + ui('\nРабочая область: ') + snapshot['workspace_id'] +
                                 (ui('\nПРОВЕРОЧНЫЙ СЕРВЕР · искусственные данные') if snapshot['test_server'] else ''))
        self.run(work, accepted, ui('Проверка подлинности и совместимости COMPASS…'))

    def enter_page(self, index):
        if index>=0:self.pages[index].box.insertWidget(0,self.message)
        if index == 3:
            self.message.setText(ui('SSH-доступ подтверждён. Осталась проверка серверной части COMPASS.'))
        else:self.message.setText(ui('Настройка подключения не запускает обучение и не обновляет сервер.'))
        self.changed()

    def invalidate(self, *, address=False):
        self.ssh = None; self.verified = False
        if address and hasattr(self, 'host_keys'):
            self.host_keys.clear(); self.trust.setChecked(False)
        if hasattr(self, 'workspaces'):
            self.invalidate_discovery()
            self.ssh_only.setChecked(False)
        self.changed()

    def changed(self):
        for page in self.pages:
            page.completeChanged.emit()

    def show_error(self, error):
        if isinstance(error, RemoteError):
            message = error.message
            if error.code == 'SOURCE_BUILD_MISMATCH':
                message = ui('SSH доступен. Версии клиента и сервера COMPASS различаются. Работающий сервер не изменён. Сохраните только SSH и согласуйте версии после завершения заданий.')
        else:
            message = ui('Не удалось завершить настройку. Проверьте выбранные файлы и доступность сервера.')
        self.message.setText(message)
        if self.currentId() == 3:
            self.app_note.setText(message)

    def run(self, function, accepted, message):
        if self.task:
            return
        self.message.setText(message)
        self.task = task = SetupTask(function, self)
        for control in self.controls:
            control.setEnabled(False)
        self.button(QWizard.BackButton).setEnabled(False)
        self.changed()
        def success(value):
            if not self.closing:
                try:
                    self.message.setText(ui('Готово. Можно продолжить настройку.'))
                    accepted(value)
                except Exception as error:
                    self.show_error(error)
        task.succeeded.connect(success)
        task.failed.connect(self.show_error)
        def finished():
            self.task = None; task.deleteLater()
            for control in self.controls:
                control.setEnabled(True)
            self.button(QWizard.BackButton).setEnabled(self.currentId() > 0)
            self.changed()
            if self.closing:
                super(AddServerWizard, self).reject()
        task.finished.connect(finished)
        task.start()

    def accept(self):
        if self.task or not self.compass_complete():
            return
        try:
            self.profile_path, self.profile = save_profile(self.name.text(), self.ssh,
                None if self.ssh_only.isChecked() else self.descriptor)
        except Exception as error:
            self.show_error(error); return
        super().accept()

    def reject(self):
        if self.task:
            self.closing = True
            self.session.cancel()
            self.message.setText(ui('Завершаю текущую проверку. Задания сервера не изменяются.'))
            return
        super().reject()

    def closeEvent(self, event):
        if self.task:
            self.reject(); event.ignore()
        else:
            super().closeEvent(event)
