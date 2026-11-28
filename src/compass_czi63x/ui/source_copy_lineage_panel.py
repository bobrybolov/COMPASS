"""Read-only lineage panel; accepted originals supplied separately, draft-only UI cannot unlock it."""
from PySide6.QtWidgets import QWidget,QVBoxLayout,QPushButton,QPlainTextEdit,QTabWidget
from compass_czi63x.contracts import canonical
from .async_calls import AsyncCalls
from .platform_panel import label
from .job_attempts_panel import table
from .input_copy_panel import fill_observation
from .foundation_client import ClientError
from .source_copy_lineage_presentation import SourceCopyOriginal,SourceCopyPresentation


class SourceCopyLineagePanel(QWidget):
    def __init__(self,client,*,namespace_id,expected_fingerprint,history=None,parent=None):
        super().__init__(parent)
        self.client,self.namespace_id,self.expected_fingerprint,self.history=client,namespace_id,expected_fingerprint,history
        self.original=self.view=self.active=None;self.generation=self.history_revision=None
        self.serial=0;self.busy=self.closed=False;self.phase="NOT_CONNECTED"
        self.calls=AsyncCalls(self);self.calls.done.connect(self._done);self.calls.failed.connect(self._failed)
        layout=QVBoxLayout(self)
        self.state_label=label("Нет отдельно сохранённых исходной команды и принятого receipt. Черновик не открывает связь.")
        layout.addWidget(self.state_label)
        self.original_label=label();layout.addWidget(self.original_label)
        layout.addWidget(label("Только связь принятой административной декларации с целостным сохранённым copy REPORT. "
            "Source PROVISIONAL, reader NOT_VERIFIED. Текущие source/cache/location/process/resources "
            "NOT_REVALIDATED; импорт NOT_GRANTED. Файлы CZI и bytes копии не читаются."))
        self.read_button=QPushButton("Прочитать связь с сохранённым copy REPORT")
        self.read_button.clicked.connect(self.read);layout.addWidget(self.read_button)
        self.tabs=QTabWidget();self.table=table(["Поле","Связь источника с сохранённым отчётом"])
        self.raw=QPlainTextEdit();self.raw.setReadOnly(True);self.raw.setLineWrapMode(QPlainTextEdit.LineWrapMode.NoWrap)
        self.request_raw=QPlainTextEdit();self.request_raw.setReadOnly(True)
        self.request_raw.setLineWrapMode(QPlainTextEdit.LineWrapMode.NoWrap)
        self.tabs.addTab(self.table,"Связь и ограничения");self.tabs.addTab(self.raw,"Полный ответ")
        self.tabs.addTab(self.request_raw,"Независимый исходный запрос")
        layout.addWidget(self.tabs);layout.addStretch(1);self._controls()

    def _current(self):
        return (self.original is not None and self.client.snapshot_cache_info()["generation"]==self.generation
            and (self.history is None or (self.history.current.project_id==self.original.project_id
                and self.history.revision==self.history_revision)))

    def _controls(self):
        current=self._current()
        self.read_button.setEnabled(not self.closed and not self.busy and current)
        if self.original is not None and not current:
            self.state_label.setText(("Прежняя связь историческая. " if self.view else "")
                +"Контекст изменился; нужны новые независимые исходные сведения.")

    def clear(self,message="Исходные сведения отозваны; нужны отдельно сохранённая команда и accepted receipt."):
        self.serial+=1;self.original=self.active=None;self.busy=False
        self.generation=self.history_revision=None;self.calls.discard_pending_reads()
        self.phase="HISTORICAL" if self.view else "NOT_CONNECTED";self.original_label.clear();self.request_raw.clear()
        self.state_label.setText(("Прежняя связь историческая. " if self.view else "")+message);self._controls()

    def navigation_changed(self):
        if self.original is not None and not self._current():self.clear("Навигация изменила исходный контекст; повторная привязка только явно.")

    def set_original(self,original):
        self.clear()
        try:
            if not isinstance(original,SourceCopyOriginal):raise ValueError("independent original absent")
            original=original.validated()
            if (original.profile.project_id!=self.namespace_id or original.profile.source_fingerprint!=self.expected_fingerprint
                or self.history is not None and self.history.current.project_id!=original.project_id):
                raise ValueError("foreign context")
            self.original=original;self.generation=self.client.snapshot_cache_info()["generation"]
            self.history_revision=None if self.history is None else self.history.revision
            self.phase="BOUND_NOT_READ"
            self.original_label.setText("Источник: "+original.source_id+" · команда: "+original.command.command_id
                +" · accepted revision: "+original.receipt.new_revision)
            self.request_raw.setPlainText(canonical(original.request.to_dict()))
            self.state_label.setText(("Прежняя связь историческая. " if self.view else "")
                +"Независимые исходные сведения переданы. Чтение отчёта ещё не запрошено.")
        except (ClientError,ValueError,TypeError,KeyError,AttributeError,RecursionError) as error:
            self.phase="INVALID_ORIGINAL";self.state_label.setText(("Прежняя связь историческая. " if self.view else "")
                +"Исходная команда/receipt не подтверждены; чтение закрыто.")
            self.state_label.setToolTip(str(error))
        self._controls()

    def read(self):
        self._controls()
        if not self.read_button.isEnabled():return
        original=self.original;prior=self.view if self.view is not None and self.view.original.key==original.key else None
        self.serial+=1;history=None if self.history is None else self.history.begin_request("source-copy-lineage")
        token=(self.serial,original.key,history,self.generation);self.active=token;self.busy=True;self.phase="LOADING"
        self.state_label.setText("Чтение только сохранённой связи; source/cache bytes не открываются…")
        self._controls();self.calls.submit_latest(token,lambda:self.client.read_source_copy_lineage(original,prior=prior))

    def _accepts(self,token):
        return (not self.closed and token==self.active and self._current()
            and (self.history is None or self.history.accepts(token[2])))

    def _done(self,token,value):
        if not self._accepts(token):
            if token==self.active and not self.closed:self.clear("Контекст изменился во время чтения; ответ не принят.")
            return
        try:
            if not isinstance(value,SourceCopyPresentation) or value.original.key!=token[1]:raise ValueError("foreign result")
            value=SourceCopyPresentation.parse(value.snapshot,original=self.original)
        except (ClientError,ValueError,TypeError,KeyError) as error:self._failed(token,error);return
        self.active=None;self.busy=False;self.view=value;self.phase="OBSERVED_LINEAGE_ONLY"
        fill_observation(self.table,value.rows);self.raw.setPlainText(canonical(value.lineage.to_dict()))
        self.state_label.setText("Связь с сохранённым copy REPORT прочитана; source остаётся PROVISIONAL / NOT_VERIFIED. "
            "Текущие bytes/location/process/resources не перепроверены; импорт NOT_GRANTED.");self._controls()

    def _failed(self,token,error):
        if token!=self.active or self.closed:return
        code=error.code if isinstance(error,ClientError) else "UI_LINEAGE_READ_FAILED"
        self.clear("Связь не подтверждена ["+code+"]; нужен свежий независимый контекст.")
        self.phase="HISTORICAL_ERROR" if self.view else "ERROR";self.state_label.setToolTip(str(error))

    def closeEvent(self,event):
        self.closed=True;self.clear();super().closeEvent(event)
