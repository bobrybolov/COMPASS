"""Application language preference and in-place Qt text updates."""

from pathlib import Path

from PySide6.QtCore import QEvent, QLibraryInfo, QObject, QSettings, QSignalBlocker, QTimer, QTranslator, Signal
from PySide6.QtWidgets import QApplication, QComboBox, QHBoxLayout, QWidget

from .qt_text import QLabel

from .route_layout import guard_form_wheels


LANGUAGES = ("ru", "en")
CATALOGS = Path(__file__).with_name("translations")


class UiLanguage(QObject):
    state_changed = Signal()
    language_changing = Signal()
    language_changed = Signal()

    def __init__(self, app, *, settings=None, catalogs=CATALOGS):
        super().__init__(app)
        self.app = app
        self.settings = settings if settings is not None else QSettings("COMPASS", "ui-v1")
        self.catalogs = catalogs
        self.language = "ru"
        self.pending = None
        self.error = None
        self._translators = []
        self._retry = QTimer(self, singleShot=True, interval=125)
        self._retry.timeout.connect(self._apply_pending)
        self._read = QTimer(self, singleShot=True)
        self._read.timeout.connect(self.read_preference)
        self.settings.sync()
        preferred = self.settings.value("language", "ru")
        if preferred not in LANGUAGES or not self._install(preferred):
            self.error = "catalog"
            self._install("ru")

    def _install(self, language):
        previous = self.language
        product = QTranslator()
        if not product.load(str(self.catalogs / f"compass_{language}.qm")) or product.language() != language:
            return False
        if previous != language:
            self.language_changing.emit()
        if not self.app.installTranslator(product):
            return False

        framework = QTranslator()
        qt_catalogs = Path(QLibraryInfo.path(QLibraryInfo.TranslationsPath))
        translators = [product]
        if language == "ru" and framework.load(str(qt_catalogs / "qtbase_ru.qm")):
            if self.app.installTranslator(framework):
                translators.append(framework)
        for translator in reversed(self._translators):
            self.app.removeTranslator(translator)
        self._translators = translators
        self.language = language
        if previous != language:
            self.language_changed.emit()
        return True

    def read_on_activation(self):
        self._read.start(0)

    def read_preference(self):
        if self.pending is not None:
            return
        self.settings.sync()
        preferred = self.settings.value("language", "ru")
        if preferred in LANGUAGES and preferred != self.language:
            self.request(preferred, persist=False)

    def request(self, language, *, persist=True):
        if language not in LANGUAGES:
            raise ValueError("Unsupported COMPASS language")
        self.pending = (language, persist)
        self.error = None
        self._apply_pending()
        if self.pending is not None:
            self.state_changed.emit()

    def _apply_pending(self):
        if self.pending is None:
            return
        language, persist = self.pending
        if language != self.language:
            modal = self.app.activeModalWidget()
            blocked = (modal is not None and not modal.property('compassLiveTranslation')) or any(
                getattr(window, "language_change_blocked", lambda: False)()
                for window in self.app.topLevelWidgets()
            )
            if blocked:
                if not self._retry.isActive():
                    self._retry.start()
                return
            if not self._install(language):
                self.error = "catalog"
        self.pending = None
        self._retry.stop()
        if self.error is None and persist:
            if self.settings.value("language", "ru") != language:
                self.settings.setValue("language", language)
                self.settings.sync()
            if self.settings.status() != QSettings.NoError:
                self.error = "settings"
        self.state_changed.emit()


def application_language():
    app = QApplication.instance()
    if not hasattr(app, "compass_ui_language"):
        app.compass_ui_language = UiLanguage(app)
    return app.compass_ui_language


class LanguageSelector(QWidget):
    def __init__(self, language):
        super().__init__()
        self.language = language
        layout = QHBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        self.caption = QLabel("Язык / Language")
        self.caption.setMinimumWidth(self.caption.sizeHint().width() + 20)
        self.combo = QComboBox()
        self.combo.setObjectName("compass-ui-language")
        self.combo.setAccessibleName(self.caption.text())
        self.combo.addItem("Русский", "ru")
        self.combo.addItem("English", "en")
        self.combo.activated.connect(self.select)
        guard_form_wheels(self.combo)
        self.caption.setBuddy(self.combo)
        layout.addWidget(self.caption)
        layout.addWidget(self.combo)
        language.state_changed.connect(self.update_choice)
        self.update_choice()

    def select(self, index):
        self.language.request(self.combo.itemData(index))

    def update_choice(self):
        pending = self.language.pending
        with QSignalBlocker(self.combo):
            self.combo.setCurrentIndex(self.combo.findData(self.language.language))
        explanation = self.tr("Язык интерфейса для всех окон COMPASS.")
        indicator = ""
        if pending is not None:
            indicator = " ⏳"
            explanation = self.tr("Язык изменится после завершения правки или закрытия диалога.")
        elif self.language.error == "catalog":
            indicator = " ⚠"
            explanation = self.tr("Каталог перевода недоступен. Сохранён действующий язык интерфейса.")
        elif self.language.error == "settings":
            indicator = " ⚠"
            explanation = self.tr("Язык изменён. Сохранить выбор для следующего запуска не удалось.")
        self.caption.setText("Язык / Language" + indicator)
        self.caption.setToolTip(explanation)
        self.combo.setToolTip(explanation)
        self.combo.setAccessibleDescription(explanation)


class MessageLabel(QLabel):
    """Keep the formatter for a UI message while accepting legacy plain text."""

    def __init__(self):
        super().__init__()
        self._message = None

    def clear(self):
        self.setText("")

    def setText(self, value):
        self._message = None
        super().setText(value)

    def set_message(self, formatter, *values):
        self._message = (formatter, values)
        self.retranslate()

    def retranslate(self):
        if self._message is not None:
            formatter, values = self._message
            super().setText(formatter(*values))


class LocalizedTexts(QObject):
    """Refresh existing widgets together after Qt changes its translators."""

    refresh_started = Signal()
    refresh_finished = Signal()

    def __init__(self, window):
        super().__init__(window)
        self.language = application_language()
        self._refreshers = []
        self._refresh = QTimer(self, singleShot=True)
        self._refresh.timeout.connect(self.retranslate)
        window.installEventFilter(self)

    def eventFilter(self, target, event):
        if event.type() == QEvent.LanguageChange:
            self._refresh.start(0)
        elif event.type() == QEvent.WindowActivate:
            self.language.read_on_activation()
        return False

    def retranslate(self):
        self.refresh_started.emit()
        for refresh in self._refreshers:
            refresh()
        self.refresh_finished.emit()

    def bind(self, setter, formatter):
        def refresh():
            setter(formatter())
        self._refreshers.append(refresh)
        refresh()

    def observe(self, refresh):
        self._refreshers.append(refresh)

    def label(self, formatter=None):
        label = MessageLabel()
        self.observe(label.retranslate)
        if formatter is not None:
            label.set_message(formatter)
        return label

    def combo_item(self, combo, formatter, value):
        index = combo.count()
        combo.addItem(formatter(), value)

        def refresh():
            with QSignalBlocker(combo):
                combo.setItemText(index, formatter())

        self.observe(refresh)
