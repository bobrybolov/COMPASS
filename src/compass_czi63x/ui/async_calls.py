"""Bounded asynchronous UI calls. No scientific work is dispatched here."""
from PySide6.QtCore import QObject, QRunnable, QThreadPool, Signal, Slot


class _Signals(QObject):
    done = Signal(object, object)
    failed = Signal(object, object)


class _Call(QRunnable):
    def __init__(self, token, function):
        super().__init__()
        self.token, self.function, self.signals = token, function, _Signals()

    @Slot()
    def run(self):
        try:
            value = self.function()
        except Exception as exc:
            self.signals.failed.emit(self.token, exc)
        else:
            self.signals.done.emit(self.token, value)


class AsyncCalls(QObject):
    done = Signal(object, object)
    failed = Signal(object, object)

    def __init__(self, parent=None):
        super().__init__(parent)
        self.pool = QThreadPool(self)
        self.pool.setMaxThreadCount(1)
        self._calls = {}
        self._latest_token = None
        self._pending_latest = None

    def submit(self, token, function):
        call = _Call(token, function)
        call.signals.done.connect(self._done)
        call.signals.failed.connect(self._failed)
        self._calls[token] = call
        self.pool.start(call)

    def submit_latest(self, token, function):
        """Read-only opt-in: one submitted read and one replaceable pending read.

        Commands must use submit(); running operations are never cancelled,
        replayed or treated as completed when a later read replaces the queue.
        Callers still reject obsolete response tokens.
        """
        if self._latest_token is not None:
            self._pending_latest = (token, function)
            return
        self._latest_token = token
        self.submit(token, function)

    def discard_pending_reads(self):
        """Drop only a not-yet-submitted read; no claim about active completion."""
        self._pending_latest = None

    def _finish_latest(self, token):
        if token != self._latest_token:
            return
        self._latest_token = None
        pending, self._pending_latest = self._pending_latest, None
        if pending is not None:
            self.submit_latest(*pending)

    @Slot(object, object)
    def _done(self, token, value):
        self._calls.pop(token, None)
        self._finish_latest(token)
        self.done.emit(token, value)

    @Slot(object, object)
    def _failed(self, token, error):
        self._calls.pop(token, None)
        self._finish_latest(token)
        self.failed.emit(token, error)
