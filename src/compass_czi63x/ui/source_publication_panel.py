"""Explicit source-publication Qt flow; retained originals, no auto query or scientific grant."""
from threading import Event
from uuid import uuid4
from PySide6.QtCore import QObject, QThread, Signal, Slot
from PySide6.QtWidgets import (QWidget,QVBoxLayout,QHBoxLayout,QGridLayout,QLabel,
    QLineEdit,QPlainTextEdit,QPushButton)
from compass_czi63x.contracts import canonical, require
from compass_czi63x.native_metadata_profile import plan_from_spec
from compass_czi63x.queue_contract import JobSpec, hash_value
from compass_czi63x.source_read_receipt_view import SourceReadReceiptView
from .async_calls import AsyncCalls
from .source_publication_client import SourcePublicationClient, PublicationPrepared, endpoint
from .source_publication_form import SourcePublicationFields, read_capacity
from .source_publication_submission import SourcePublicationGateway


def label(value=""):
    w=QLabel(value);w.setWordWrap(True);return w


class _GuiGuard(QObject):
    """Evaluate widget signatures only on the GUI thread, including blocked Qt signals."""
    requested=Signal(object)

    def __init__(self,parent):
        super().__init__(parent);self.requested.connect(self._check)

    @Slot(object)
    def _check(self,item):
        fn,event,answer=item
        try:answer.append(bool(fn()))
        except Exception:answer.append(False)
        finally:event.set()

    def check(self,fn):
        if QThread.currentThread()==self.thread():
            try:return bool(fn())
            except Exception:return False
        event=Event();answer=[]
        self.requested.emit((fn,event,answer))
        return bool(event.wait(2) and answer and answer[0])


class SourcePublicationPanel(QWidget):
    inventoryRefreshRequested=Signal()
    retainedReportRequested=Signal(object,object)
    historicalParentRequested=Signal(object,object)

    def __init__(self,client,*,profile,profile_root,history=None,environment_kind=None,parent=None):
        super().__init__(parent)
        self.client,self.profile,self.history=client,profile,history
        self.reads=SourcePublicationClient(client,profile,profile_root)
        self.gateway=SourcePublicationGateway(client,profile,profile_root)
        self.environment_kind=environment_kind
        self.source=self.source_id=self.report=self.parent_status=self.job=self.plan=None
        self.source_key=self.report_key=self.job_key=None
        self._states={}
        self.original=self.proof=self.prepared=self.outcome=self.recipient=self.receipt_view=None
        self.retained_recovery=None;self._retained_nonce=None;self._receipt_guard=None
        self.generated_fields=None;self.last_archived_record=None
        self.last_rejected_record=self.last_rejected_archive=None
        self.serial=0;self.active=None;self.busy=False;self.closed=False
        self.mode="CURRENT";self.phase="NO_ORIGINAL";self.last_error=None
        self.probe=_GuiGuard(self)
        self.calls=AsyncCalls(self);self.calls.done.connect(self._done);self.calls.failed.connect(self._failed)
        layout=QVBoxLayout(self)
        layout.addWidget(label("Публикация чтения источника"))
        self.state_label=label("Выберите источник, полный сохранённый отчёт и исходное задание на соответствующих экранах.")
        self.source_label=label("Источник: не выбран")
        self.report_label=label("Полный сохранённый отчёт: не выбран")
        self.job_label=label("Исходное задание и его неизменный план: не выбраны")
        for w in (self.state_label,self.source_label,self.report_label,self.job_label):layout.addWidget(w)
        layout.addWidget(label("Причина публикации — явное основание:"))
        self.reason=QPlainTextEdit();self.reason.setMaximumHeight(64);layout.addWidget(self.reason)
        row=QHBoxLayout()
        self.producer_capacity=QLineEdit("0");self.receipt_capacity=QLineEdit("0");self.view_capacity=QLineEdit("0")
        for title,w in (("Запись выполнения, полный ответ (байт)",self.producer_capacity),
                        ("Полная квитанция публикации (байт)",self.receipt_capacity),
                        ("Чтение квитанции, полный ответ (байт)",self.view_capacity)):
            row.addWidget(label(title));w.setMaximumWidth(100);row.addWidget(w)
        layout.addLayout(row)
        layout.addWidget(label("0 — предел не задан. Пределы не расширяются после ошибки. Новые служебные IDs создаются один раз при явной подготовке и доступны в деталях."))
        grid=QGridLayout();layout.addLayout(grid)
        definitions=[
            ("observe_button","Проверить выбранные данные",self.observe),
            ("producer_button","Прочитать запись выполнения",self.read_producer),
            ("prepare_button","Подготовить публикацию",self.prepare),
            ("publish_button","Опубликовать чтение источника",self.publish),
            ("restore_button","Восстановить сохранённый запрос",self.restore),
            ("recipient_button","Проверить исходное подключение",self.verify_recipient),
            ("retry_button","Повторить исходный запрос",self.retry),
            ("repair_button","Сохранить полученный ответ",self.repair),
            ("receipt_button","Прочитать квитанцию",self.read_receipt),
            ("retained_button","Перечитать исходный отчёт",self.request_retained_report),
            ("parent_button","Открыть исходный отчёт из квитанции",self.open_receipt_parent),
            ("refresh_button","Обновить список источников",self.inventoryRefreshRequested.emit),
            ("finalize_button","Завершить принятую запись запроса",self.finalize),
            ("repair_rejection_button","Сохранить доказательство отклонения",self.repair_initial_rejection),
            ("retire_rejection_button","Завершить исходный отклонённый запрос",self.retire_initial_rejection),
            ("new_button","Новая публикация",self.new_request),
        ]
        self._buttons=[]
        for i,(name,title,fn) in enumerate(definitions):
            w=QPushButton(title);setattr(self,name,w);w.clicked.connect(fn);grid.addWidget(w,i//3,i%3);self._buttons.append(w)
        self.evidence=label();layout.addWidget(self.evidence)
        self.details_button=QPushButton("Показать read-only детали и IDs");self.details_button.setCheckable(True)
        layout.addWidget(self.details_button)
        self.details=QPlainTextEdit();self.details.setReadOnly(True);self.details.setVisible(False)
        layout.addWidget(self.details,1);self.details_button.toggled.connect(self.show_details)
        self.diagnostics=QPlainTextEdit();self.diagnostics.setReadOnly(True);self.diagnostics.setMaximumHeight(80);layout.addWidget(self.diagnostics)
        layout.addWidget(label("Чтение при capture не подтверждает текущую свежесть CZI. Публикация не запускает worker, подготовку, обработку пикселей или науку; geometry/channel/biological/GT/CHECK gates сохраняются."))
        self.producer_capacity.textChanged.connect(self._producer_edited)
        self.receipt_capacity.textChanged.connect(self._prepare_edited)
        self.reason.textChanged.connect(self._prepare_edited)
        self.view_capacity.textChanged.connect(self._view_edited)
        self._controls()

    def _clear_candidate(self):
        self.prepared=None;self.generated_fields=None

    def _invalidate(self):
        self.serial+=1;self.original=self.proof=None;self._clear_candidate();self.recipient=None;self.receipt_view=None

    def _producer_edited(self,*_):
        self.serial+=1;self.proof=None;self._clear_candidate();self._controls()

    def _prepare_edited(self,*_):
        self.serial+=1;self._clear_candidate();self._controls()

    def _view_edited(self,*_):
        self.serial+=1;self.receipt_view=None;self._controls()

    def _bind_state(self,name,state):
        self._states[name]=(state,state() if state else None)

    def bind_source(self,inventory,source_id,*,selection_state=None):
        self._invalidate();self.mode="CURRENT";self._retained_nonce=None
        self.source,self.source_id=inventory,source_id
        self.source_key=hash_value(dict(snapshot=inventory.snapshot.data,revision=inventory.snapshot.revision,source_id=source_id))
        self.environment_kind=inventory.snapshot.environment_kind
        path=next(row.to_dict()["relative_path"] for row in inventory.sources if row.to_dict()["id"]==source_id)
        self.source_label.setText("Выбран источник: "+path+". Текущие байты не перечитывались.")
        self._bind_state("source",selection_state);self.phase="NO_ORIGINAL";self._controls()

    def bind_report(self,report,parent,*,selection_state=None,recovery_read_token=None):
        self._invalidate()
        if self.mode=="RECOVERY" and self.outcome is not None:
            require(self._retained_nonce is not None and recovery_read_token==self._retained_nonce,
                "После восстановления нужен отдельный явно запрошенный metadata READ, не прежний cached отчёт.")
            self.outcome.record.require_report(report)
            self._retained_nonce=None
            self.retained_recovery=report
            self.report_label.setText("Отдельно прочитанный исторический metadata отчёт совпал с запечатанными hashes. Это не новый candidate.")
        else:
            self.report,self.parent_status=report,parent
            self.report_key=hash_value(dict(report=report.report.to_dict(),parent=parent.to_dict()))
            self.environment_kind=report.report.to_dict()["environment_kind"]
            self.report_label.setText("Полный сохранённый отчёт выбран. Родитель подтверждён как сохранённый [COMMITTED].")
        self._bind_state("report",selection_state);self._controls()

    def bind_job(self,job,*,selection_state=None):
        self._invalidate();self.mode="CURRENT";self._retained_nonce=None
        job=JobSpec.from_dict(job.to_dict())
        plan=plan_from_spec(job.to_dict(),self.profile)
        self.job,self.plan=job,plan;self.job_key=hash_value(job.to_dict())
        self.environment_kind=job.to_dict()["environment_kind"]
        self.job_label.setText("Исходное задание выбрано на экране задач; его полный неизменный план сохранён.")
        self._bind_state("job",selection_state);self._controls()

    def navigation_changed(self):
        self.serial+=1;self.recipient=None
        self.original=self.proof=self.prepared=None;self.generated_fields=None;self.receipt_view=None
        self.phase="STALE_CONTEXT"
        self._controls()

    def _signature(self):
        return (self.source_key,self.report_key,self.job_key,self.mode,
            self.outcome.record.sha256 if self.outcome else None,
            self.producer_capacity.text(),self.receipt_capacity.text(),self.view_capacity.text(),
            self.reason.toPlainText(),tuple((k,fn() if fn else None) for k,(fn,_) in sorted(self._states.items())))

    def _current_inputs(self):
        return (self.mode=="CURRENT" and self.outcome is None and all(x is not None for x in
            (self.source,self.source_id,self.report,self.parent_status,self.job,self.plan))
            and (self.history is None or self.history.current.project_id==self.source.snapshot.data["project_id"])
            and all(fn is None or fn()==saved for fn,saved in self._states.values()))

    def _record_context(self):
        return self.outcome is not None and (self.history is None
            or self.history.current.project_id==self.outcome.record.request.to_dict()["project_id"])

    def _guard(self):
        signature=self._signature();serial=self.serial
        history_token=self.history.begin_request() if self.history is not None else None
        def current():
            return (not self.closed and self.serial==serial
                and (self.history is None or self.history.accepts(history_token))
                and self._signature()==signature)
        return current

    def _run(self,kind,action,*,mutation=False):
        if self.busy or self.closed:return
        self.serial+=1
        # Retire current admission before a new READ can fail or become stale.
        # Exact previous 304 data is already captured by the caller's lambda.
        # Sealed mutation originals/archives are never cleared by these reads.
        if not mutation:
            if kind=="context":
                self.original=self.proof=None
                self._clear_candidate()
            elif kind=="producer":
                self.proof=None
                self._clear_candidate()
            elif kind in {"recipient","retained-parent","historical-parent"}:
                self.recipient=None
            elif kind=="receipt":
                self.receipt_view=None
                self._receipt_guard=None
        current=self._guard()
        token=("source-publication",self.serial,kind)
        self.active=(token,current,mutation);self.busy=True;self.last_error=None
        self.phase=("LOCAL_REJECTION_OPERATION" if kind in {"repair-rejection","retire-rejection"}
            else "SUBMITTING" if mutation else "READING_"+kind.upper())
        self.diagnostics.clear();self._controls()
        # Widget getters run in the queued GUI probe, never in a worker.
        self.calls.submit(token,lambda:action(lambda:self.probe.check(current)))

    def _error(self,error):
        self.last_error=error;self.phase="ERROR"
        self.diagnostics.setPlainText(str(getattr(error,"code","ERROR"))+": "+str(error))
        self._controls()

    def observe(self):
        try:
            require(self._current_inputs(),"Выберите независимые current source/report/JobSpec.")
            args=dict(report=self.report,parent=self.parent_status,job=self.job,plan=self.plan,
                inventory=self.source,source_id=self.source_id)
            self._run("context",lambda guard:self.reads.observe_context(**args,guard=guard))
        except Exception as e:self._error(e)

    def read_producer(self):
        try:
            require(self.original is not None and self.outcome is None and self._current_inputs(),"Сначала подтвердите выбранный контекст.")
            original=self.original;cap=read_capacity(self.producer_capacity.text(),kind="producer");previous=self.proof
            self._run("producer",lambda guard:self.reads.producer(original,max_output_bytes=cap,previous=previous,guard=guard))
        except Exception as e:self._error(e)

    def prepare(self):
        try:
            require(not self.busy and self.outcome is None and self.original is not None and self.proof is not None
                and self._current_inputs(),"Нужны независимо выбранные originals и явное чтение producer.")
            require(self.proof.request.to_dict()["max_output_bytes"]==read_capacity(self.producer_capacity.text(),kind="producer"),
                "Producer budget changed; explicitly read the new request.")
            if self.generated_fields is None:
                self.generated_fields=SourcePublicationFields.from_text(dict(command_id=str(uuid4()),
                    new_source_revision_id=str(uuid4()),read_receipt_id=str(uuid4()),
                    reason=self.reason.toPlainText(),max_receipt_bytes=self.receipt_capacity.text()))
            self.prepared=PublicationPrepared.create(original=self.original,proof=self.proof,fields=self.generated_fields)
            self.phase="CANDIDATE_PROPOSED";self.last_error=None;self._controls()
        except Exception as e:self._error(e)

    def _prepared_current(self):
        if self.prepared is None or self.original is None or self.proof is None:return False
        r=self.prepared.request.to_dict()
        return (self._current_inputs() and self.prepared.original.key==self.original.key
            and r["reason"]==self.reason.toPlainText()
            and r["max_receipt_bytes"]==read_capacity(self.receipt_capacity.text(),kind="producer")
            and self.prepared.proof.request.to_dict()["max_output_bytes"]==read_capacity(self.producer_capacity.text(),kind="producer"))

    def publish(self):
        try:
            require(self.outcome is None and self._prepared_current(),
                "Подготовьте отдельную proposed публикацию; автоматической отправки нет.")
            prepared=self.prepared.validated()
            self._run("publish",lambda guard:self.gateway.submit(prepared,guard=guard),mutation=True)
        except Exception as e:self._error(e)

    def restore(self):
        try:
            require(self.environment_kind in {"REAL","SYNTHETIC"},"Сначала выберите подтверждённую среду проекта.")
            # Intentionally local and synchronous: no producer/metadata/receipt/network call.
            value=self.gateway.restore(self.environment_kind)
            self._invalidate();self.retained_recovery=None;self.prepared=None;self._retained_nonce=None
            self.mode="RECOVERY";self.outcome=value
            self.source=self.source_id=self.report=self.parent_status=self.job=self.plan=None
            self.source_key=self.report_key=self.job_key=None;self._states.clear()
            if value is not None:
                r=value.record.request.to_dict()
                self.source_label.setText("Сохранённый источник: "+r["original_native_plan"]["source_plan"]["source_record"]["relative_path"]+" (история).")
                self.report_label.setText("Полный отчёт не восстановлен; требуется отдельное явное чтение.")
                self.job_label.setText("Полное исходное задание сохранено до отправки запроса.")
                self.reason.setPlainText(r["reason"])
                self.receipt_capacity.setText(str(r["max_receipt_bytes"]))
            self.phase=value.state if value else "NO_SAVED_REQUEST"
            self._controls()
        except Exception as e:self._error(e)

    def verify_recipient(self):
        try:
            require(not self._initial_rejection_path(),"Первоначальное отклонение имеет отдельный локальный путь; повтор не отправляется.")
            require(self._record_context(),"Восстановите исходный запрос в его проекте.")
            outcome=self.outcome
            self._run("recipient",lambda guard:self.gateway.verify_recipient(outcome,guard=guard))
        except Exception as e:self._error(e)

    def retry(self):
        try:
            require(not self._initial_rejection_path(),"Первоначальное отклонение имеет отдельный локальный путь; повтор не отправляется.")
            require(self._record_context() and self.recipient is not None and self.outcome.receipt is None,
                "Нужны exact original и отдельная проверка адресата.")
            outcome,recipient=self.outcome,self.recipient
            self._run("retry",lambda guard:self.gateway.retry_original(outcome,recipient,guard=guard),mutation=True)
        except Exception as e:self._error(e)

    def repair(self):
        try:
            require(self.outcome is not None and self.outcome.receipt is not None,
                "Нужен уже полученный ответ; repair не повторяет POST.")
            self.outcome=self.gateway.retry_original(self.outcome)
            self.phase=self.outcome.state;self._controls()
        except Exception as e:self._error(e)

    def read_receipt(self):
        try:
            require(not self._initial_rejection_path(),"Первоначальное отклонение имеет отдельный локальный путь; повтор не отправляется.")
            require(self._record_context(),"Нужен полный исходный запрос и его выбранный проект.")
            record=self.outcome.record;cap=read_capacity(self.view_capacity.text(),kind="receipt");previous=self.receipt_view
            def read(guard):
                revision=self.reads.current_registry_revision(record,guard=guard)
                # Current CAS is a separate authenticated metadata read, never rebased into original_command.
                prior=previous if previous is not None and previous.request.to_dict()["expected_registry_revision"]==revision else None
                return self.reads.receipt(record,expected_registry_revision=revision,
                    max_output_bytes=cap,previous=prior,guard=guard)
            self._run("receipt",read)
        except Exception as e:self._error(e)

    def request_retained_report(self):
        try:
            require(not self._initial_rejection_path(),"Первоначальное отклонение имеет отдельный локальный путь; повтор не отправляется.")
            require(self._record_context(),"Нужен полный исходный запрос и его выбранный проект.")
            require(not self.closed and not self.busy,"Сейчас другое действие выполняется.")
            self._retained_nonce=str(uuid4())
            outcome=self.outcome
            self._run("retained-parent",lambda guard:self.gateway.verify_recipient(outcome,guard=guard))
        except Exception as e:self._error(e)

    def open_receipt_parent(self):
        try:
            require(not self._initial_rejection_path(),"Первоначальное отклонение имеет отдельный локальный путь; повтор не отправляется.")
            require(self._record_context() and self.receipt_view is not None,"Сначала явно прочитайте полную квитанцию в её проекте.")
            require(not self.closed and not self.busy and self._receipt_guard is not None and self._receipt_guard()
                and self.receipt_view.endpoint==endpoint(self.client)
                and self.receipt_view.cache_generation==self.client.snapshot_cache_info()["generation"],
                "Контекст полной квитанции изменился; прочитайте её заново.")
            view=self.receipt_view.validated()
            SourceReadReceiptView.from_dict(view.view.to_dict(),request=view.request)
            original=view.request.to_dict()["original_command"]
            require(original==self.outcome.record.command_dict,"Receipt original command differs.")
            self._retained_nonce=str(uuid4())
            outcome=self.outcome
            self._run("historical-parent",lambda guard:self.gateway.verify_recipient(outcome,guard=guard))
        except Exception as e:self._error(e)

    def finalize(self):
        try:
            require(self._record_context() and self.outcome.archive_saved,"Нужен сохранённый ответ принятия и его проект.")
            self.outcome=self.gateway.finalize(self.outcome)
            self.phase=self.outcome.state;self._controls()
        except Exception as e:self._error(e)

    def new_request(self):
        try:
            require(self.outcome is not None,"Сначала завершите исходную локальную запись.")
            accepted=(self.outcome.state=="ARCHIVED_ACCEPTED_PUBLICATION" and self.outcome.archive_saved)
            rejected=(self.outcome.state=="INITIAL_REJECTION_RETIRED" and self.outcome.rejection_archive_saved
                and self.outcome.rejection is not None)
            require(accepted or rejected,"Сначала явно завершите принятую или доказанно отклонённую запись; UNKNOWN сохраняется.")
            if accepted:self.last_archived_record=self.outcome.record
            else:
                self.last_rejected_record=self.outcome.record
                self.last_rejected_archive=self.outcome.rejection
            self.outcome=None;self.mode="CURRENT";self._invalidate()
            self.source=self.source_id=self.report=self.parent_status=self.job=self.plan=None
            self.source_key=self.report_key=self.job_key=None;self._states.clear();self._retained_nonce=None
            self.reason.clear()
            for widget in (self.producer_capacity,self.receipt_capacity,self.view_capacity):widget.setText("0")
            self.source_label.setText("Источник: не выбран")
            self.report_label.setText("Полный сохранённый отчёт: не выбран")
            self.job_label.setText("Исходное задание и его неизменный план: не выбраны")
            self.last_error=None;self.diagnostics.clear()
            self.phase="NO_ORIGINAL";self._controls()
        except Exception as error:self._error(error)

    def _done(self,token,value):
        if self.active is None or token!=self.active[0]:return
        _,current,mutation=self.active
        fresh=current();self.active=None;self.busy=False
        kind=token[2]
        if mutation:
            self.outcome=value;self.recipient=None;self.receipt_view=None
            self.mode="RECOVERY"
            self.phase=value.state if fresh else ("ACCEPTED_HISTORICAL" if value.receipt is not None else value.state)
        elif not fresh:
            self.phase="STALE_CONTEXT"
        elif kind=="context":
            self.original=value;self.proof=None;self._clear_candidate();self.phase="READY_FOR_PRODUCER_READ"
        elif kind=="producer":
            self.proof=value;self._clear_candidate();self.phase="PRODUCER_OBSERVED"
        elif kind=="recipient":
            self.recipient=value;self.phase="ORIGINAL_RECIPIENT_VERIFIED"
        elif kind=="receipt":
            self.receipt_view=value;self._receipt_guard=current;self.phase=value.view.to_dict()["source_membership"]
        elif kind in {"retained-parent","historical-parent"}:
            self.recipient=value;self.phase="ORIGINAL_RECIPIENT_VERIFIED"
            parent=self.outcome.record.request.to_dict()["expected_parent"]
            signal=self.retainedReportRequested if kind=="retained-parent" else self.historicalParentRequested
            signal.emit(parent,self.outcome.record)
        if not self.closed:self._controls()

    def _failed(self,token,error):
        if self.active is None or token!=self.active[0]:return
        self.active=None;self.busy=False
        if not self.closed:self._error(error)

    def show_details(self,checked=None):
        self.details.setVisible(self.details_button.isChecked())
        self._details()

    def _details(self):
        if not self.details_button.isChecked():self.details.clear();return
        data={"phase":self.phase,"scientific_qualification":"NOT_RUN","current_source_freshness":"NOT_REVALIDATED"}
        if self.outcome is not None:
            data["original_command"]=self.outcome.record.command_dict
            data["original_record_sha256"]=self.outcome.record.sha256
            data["retained_report_reference"]=self.outcome.record.data["report_reference"]
            data["accepted_receipt"]=None if self.outcome.receipt is None else self.outcome.receipt.body
            data["archive_saved"]=self.outcome.archive_saved
            data["initial_rejection"]=None if self.outcome.rejection is None else self.outcome.rejection.data
            data["rejection_archive_saved"]=self.outcome.rejection_archive_saved
        elif self.prepared is not None:
            data["original_command"]=__import__("json").loads(self.prepared.command.to_bytes())
            data["proposed_candidate"]=self.prepared.candidate.to_dict()
        elif self.proof is not None:data["recorded_producer"]=self.proof.view.to_dict()
        if self.receipt_view is not None:data["receipt_view"]=self.receipt_view.view.to_dict()
        if self.last_rejected_archive is not None:
            data["previous_initial_rejection"]=self.last_rejected_archive.data
        self.details.setPlainText(canonical(data))

    def _controls(self):
        idle=not self.busy and not self.closed
        current=False
        try:current=self._current_inputs()
        except Exception:pass
        def cap(widget,kind):
            try:return read_capacity(widget.text(),kind=kind)>0
            except Exception:return False
        self.observe_button.setEnabled(bool(idle and current))
        self.producer_button.setEnabled(bool(idle and self.original is not None and self.outcome is None and cap(self.producer_capacity,"producer")))
        self.prepare_button.setEnabled(bool(idle and current and self.original is not None and self.proof is not None and self.proof.view.to_dict()["job_record"]["observed_state"]=="SUCCEEDED" and self.prepared is None
            and cap(self.receipt_capacity,"producer") and self.reason.toPlainText().strip()))
        try:prepared_current=self._prepared_current()
        except Exception:prepared_current=False
        self.publish_button.setEnabled(bool(idle and current and prepared_current))
        self.restore_button.setEnabled(bool(idle and self.environment_kind in {"REAL","SYNTHETIC"}))
        saved=self.outcome is not None
        saved_context=self._record_context()
        rejection_path=self._initial_rejection_path()
        remote_saved_context=saved_context and not rejection_path
        self.recipient_button.setEnabled(bool(idle and remote_saved_context))
        self.retry_button.setEnabled(bool(idle and remote_saved_context and self.recipient is not None and self.outcome.receipt is None))
        self.repair_button.setEnabled(bool(idle and saved and self.outcome.receipt is not None and not self.outcome.archive_saved))
        self.receipt_button.setEnabled(bool(idle and remote_saved_context and cap(self.view_capacity,"receipt")))
        self.retained_button.setEnabled(bool(idle and remote_saved_context))
        receipt_current=False
        try:receipt_current=bool(self.receipt_view is not None and callable(self._receipt_guard) and self._receipt_guard())
        except Exception:pass
        self.parent_button.setEnabled(bool(idle and remote_saved_context and receipt_current))
        self.refresh_button.setEnabled(bool(idle and saved and self.outcome.receipt is not None))
        self.finalize_button.setEnabled(bool(idle and saved_context and self.outcome.archive_saved and self.phase!="ARCHIVED_ACCEPTED_PUBLICATION"))
        self.repair_rejection_button.setEnabled(bool(idle and saved_context and rejection_path
            and self.outcome.rejection is not None and not self.outcome.rejection_archive_saved))
        self.retire_rejection_button.setEnabled(bool(idle and saved_context and rejection_path
            and self.outcome.rejection is not None and self.outcome.rejection_archive_saved
            and self.outcome.state in {"INITIAL_REJECTION_OBSERVED","RESTORED_INITIAL_REJECTION"}))
        self.new_button.setEnabled(bool(idle and saved and (
            (self.outcome.state=="ARCHIVED_ACCEPTED_PUBLICATION" and self.outcome.archive_saved)
            or (self.outcome.state=="INITIAL_REJECTION_RETIRED" and self.outcome.rejection_archive_saved))))
        for w in (self.reason,self.producer_capacity,self.receipt_capacity):
            w.setEnabled(bool(idle and not saved))
        self.view_capacity.setEnabled(idle)
        states={
            "INITIAL_REJECTION_OBSERVED":"Сохранено доказательство первоначального отклонения. Можно отдельно завершить локальную запись; это не отмена на сервере.",
            "INITIAL_REJECTION_ARCHIVE_PENDING":"Доказательство первоначального отклонения получено; требуется локальное сохранение. Повтор не отправляется.",
            "RESTORED_INITIAL_REJECTION":"Доказательство первоначального отклонения восстановлено локально, без сети.",
            "INITIAL_REJECTION_RETIRED":"Исходная локальная запись завершена, история сохранена. Новая публикация открывается отдельно.",
            "LOCAL_REJECTION_OPERATION":"Локальное сохранение или завершение записи; сеть не используется, серверная публикация не отменяется.",
            "NO_ORIGINAL":"Выберите источник, полный сохранённый отчёт и исходное задание.",
            "READY_FOR_PRODUCER_READ":"Контекст сопоставлен. Запись выполнения ещё не прочитана.",
            "PRODUCER_OBSERVED":"Запись выполнения прочитана; допуск к публикации проверяется отдельно.",
            "CANDIDATE_PROPOSED":"Подготовлено предложение. Публикация ещё не выполнена [NOT_PERFORMED].",
            "UNKNOWN":"Исход запроса неизвестен. Исходная команда сохранена; автоматического повтора нет.",
            "RESTORED_UNKNOWN":"Восстановлен исходный запрос локально, без сети. Исход остаётся неизвестным.",
            "REJECTED_RESPONSE":"Сервер вернул отклонение. Исходный запрос сохранён; IDs/CAS не заменяются.",
            "ACCEPTED_PUBLICATION":"Публикация принята; ответ сохранён. Текущая свежесть CZI не перепроверена.",
            "ACCEPTED_HISTORICAL":"Принятие сохранено как история; текущий контекст изменился.",
            "ACCEPTED_ARCHIVE_PENDING":"Ответ принятия получен. Требуется локальное сохранение, без повторного POST.",
            "RESTORED_ACCEPTED_ARCHIVE":"Восстановлен сохранённый ответ принятия. Новый запрос не отправлялся.",
            "ACTIVE_CURRENT_SOURCE":"Квитанция относится к точной текущей source revision; bytes остаются NOT_REVALIDATED.",
            "HISTORICAL_SUPERSEDED_SOURCE":"Историческая квитанция: опубликованная source revision уже не активна.",
            "ORIGINAL_RECIPIENT_VERIFIED":"Адресат исходного запроса проверен. Возможен отдельный явный exact retry.",
            "ARCHIVED_ACCEPTED_PUBLICATION":"Принятая запись завершена; архив и исходная команда сохранены.",
            "NO_SAVED_REQUEST":"Сохранённого pending запроса в выбранной среде нет.",
            "STALE_CONTEXT":"Контекст изменился; прежний read/proposal не применяется к новому выбору.",
            "ERROR":"Действие закрыто из-за ошибки; исходные данные и pending сохраняются.",
        }
        env=("SYNTHETIC — тестовые данные. " if self.environment_kind=="SYNTHETIC" else
             "REAL — регистрационная история. " if self.environment_kind=="REAL" else "")
        text=states.get(self.phase,"Выполняется "+self.phase+"; повтор не запускается.")
        self.state_label.setText(env+text)
        if self.outcome is not None and self.outcome.error:self.diagnostics.setPlainText(self.outcome.error)
        if self.proof is not None:
            self.evidence.setText("Записанное выполнение: "+self.proof.view.to_dict()["job_record"]["observed_state"]+
                "; observation, не publication admission. Preparation/science NOT_RUN.")
        else:self.evidence.setText("Current source/process/resources freshness NOT_REVALIDATED; preparation/science NOT_RUN.")
        self._details()

    def closeEvent(self,event):
        self.closed=True;self.serial+=1
        # Commands use submit(), not disposable latest-read cancellation. Worker archives before GUI guards.
        self.calls.discard_pending_reads()
        if not self.calls.pool.waitForDone(31000):
            event.ignore();return
        super().closeEvent(event)

    def _initial_rejection_path(self):
        return self.outcome is not None and (self.outcome.rejection is not None
            or self.outcome.state in {"INITIAL_REJECTION_OBSERVED","INITIAL_REJECTION_ARCHIVE_PENDING",
                "RESTORED_INITIAL_REJECTION","INITIAL_REJECTION_RETIRED"})

    def repair_initial_rejection(self):
        try:
            require(self._record_context() and self.outcome.rejection is not None
                and not self.outcome.rejection_archive_saved,
                "Нужно то же полученное доказательство первоначального отклонения; UNKNOWN не заменяется.")
            outcome=self.outcome
            self._run("repair-rejection",lambda guard:self.gateway.repair_initial_rejection(outcome),mutation=True)
        except Exception as error:self._error(error)

    def retire_initial_rejection(self):
        try:
            require(self._record_context() and self.outcome.rejection is not None
                and self.outcome.rejection_archive_saved and self.outcome.state in {
                    "INITIAL_REJECTION_OBSERVED","RESTORED_INITIAL_REJECTION","INITIAL_REJECTION_RETIRED"},
                "Для завершения нужен отдельный сохранённый архив первоначального отклонения; UNKNOWN сохраняется.")
            outcome=self.outcome
            self._run("retire-rejection",lambda guard:self.gateway.retire_initial_rejection(outcome),mutation=True)
        except Exception as error:self._error(error)
