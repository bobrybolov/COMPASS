"""Review native identity evidence and publish a new, coherent experiment root."""

from .ui_text import ui, join_text
import getpass
import html
from pathlib import Path
import time

from PySide6.QtCore import QTimer, Signal
from PySide6.QtWidgets import QVBoxLayout, QHBoxLayout
from .qt_text import QDialog, QFormLayout, QLineEdit, QComboBox, QLabel, QPushButton, QTextBrowser, QFileDialog, QCheckBox

from . import experiment_manager as M, experiment_identity as I, experiment_state as S
from .adaptive_ui import Task
from .remote_contracts import read_json, require


class IdentityDialog(QDialog):
    rootChanged=Signal(str)

    def __init__(self,root,parent=None):
        super().__init__(parent);self.root=Path(root).resolve();self.setWindowTitle(ui('Идентичности и расположения проектов'))
        self.resize(960,800);self.task=None;self.reviewed=None;self.result_root=None;self.started=0.
        self.can_write=True
        layout=QVBoxLayout(self);self.authority=QLabel();self.authority.setWordWrap(True);layout.addWidget(self.authority)
        self.info=QLabel(ui('Сначала проверьте доказательства. Название не подтверждает тождество. Исходные базы, модели и результаты не переписываются.'))
        self.info.setWordWrap(True);layout.addWidget(self.info)
        form=QFormLayout();layout.addLayout(form)
        self.canonical=QComboBox();value=M.read(root)
        for pid,p in value['projects'].items():self.canonical.addItem(p['title']+' · '+pid,pid)
        self.old=QLineEdit();line=QHBoxLayout();line.addWidget(self.old);self.pick_old=QPushButton(ui('Выбрать…'));self.pick_old.clicked.connect(self.choose_old);line.addWidget(self.pick_old)
        self.relation=QComboBox()
        for title,code in [(ui('Та же съёмка: исторический UUID'),'SAME_ACQUISITION'),
            (ui('Другое наблюдение того же образца'),'DIFFERENT_OBSERVATION'),
            (ui('Другой биологический образец'),'DIFFERENT_SPECIMEN'),(ui('Не определено'),'UNDETERMINED')]:self.relation.addItem(title,code)
        self.axes=QLineEdit();self.axes.setPlaceholderText(ui('Обычно не требуется: диапазоны берутся из зарегистрированных CZI'))
        axes_line=QHBoxLayout();axes_line.addWidget(self.axes);self.pick_axes=QPushButton(ui('Выбрать опись…'));self.pick_axes.clicked.connect(self.choose_axes);axes_line.addWidget(self.pick_axes)
        self.author=QLineEdit(getpass.getuser());self.reason=QLineEdit();self.reason.setPlaceholderText(ui('Основание связи, например восстановление исторической копии'))
        self.confirm_subject=QCheckBox(ui('Я подтверждаю: другое наблюдение принадлежит тому же биологическому образцу'))
        self.destination=QLineEdit(str(self.root.with_name(self.root.name+'-managed')))
        for label,w in [(ui('Рабочий проект'),self.canonical),(ui('Исторический / другой проект'),line),
            (ui('Отношение'),self.relation),(ui('Дополнительная опись осей'),axes_line),(ui('Автор'),self.author),
            (ui('Основание'),self.reason),(ui('Новый каталог эксперимента'),self.destination)]:form.addRow(label,w)
        layout.addWidget(self.confirm_subject)
        self.details=QTextBrowser();layout.addWidget(self.details,1)
        self.status=QLabel(ui('Предпросмотр ещё не выполнен.'));self.status.setWordWrap(True);layout.addWidget(self.status)
        row=QHBoxLayout();layout.addLayout(row)
        self.adopt=QPushButton(ui('Перенести право записи…'));self.adopt.clicked.connect(self.adopt_authority);row.addWidget(self.adopt)
        self.inspect=QPushButton(ui('Проверить и показать изменения'));self.inspect.clicked.connect(self.preview);row.addWidget(self.inspect)
        self.apply=QPushButton(ui('Согласовать'));self.apply.setEnabled(False);self.apply.clicked.connect(self.save);row.addWidget(self.apply)
        self.close_button=QPushButton(ui('Закрыть'));self.close_button.clicked.connect(self.close);row.addWidget(self.close_button)
        for b in (self.pick_old,self.pick_axes,self.apply,self.adopt,self.close_button):b.setAutoDefault(False)
        self.inspect.setDefault(True)
        for edit in (self.old,self.axes,self.reason,self.author,self.destination):edit.textChanged.connect(self.invalidate)
        self.canonical.currentIndexChanged.connect(self.invalidate);self.relation.currentIndexChanged.connect(self.invalidate)
        self.confirm_subject.toggled.connect(self.invalidate)
        self.timer=QTimer(self);self.timer.timeout.connect(self.pulse);self.timer.start(1000)
        self.fields=[self.canonical,self.old,self.axes,self.relation,self.reason,self.author,self.destination,
                     self.confirm_subject,self.pick_old,self.pick_axes]
        self.describe_authority();self.options()

    def describe_authority(self):
        if S.managed(self.root):
            value=S.read(self.root)
            try:S.writable(value,self.root);self.can_write=True;state=ui('Запись разрешена на этом authority')
            except Exception:self.can_write=False;state=ui('Реплика: только чтение. Требуется отдельный перенос authority')
            self.authority.setText(state+' · epoch '+str(value['authority_epoch'])+' · '+str(self.root))
            self.destination.setEnabled(False)
        else:self.authority.setText(ui('Исторический реестр. Результат согласования будет сохранён в новом каталоге; исходный сохранится.\n')+str(self.root))
        self.adopt.setVisible(S.managed(self.root) and not self.can_write)

    def adopt_authority(self):
        dialog=AuthorityDialog(self.root,self)
        if dialog.exec():self.describe_authority();self.invalidate()

    def options(self):
        repeat=self.relation.currentData()=='DIFFERENT_OBSERVATION'
        self.confirm_subject.setVisible(repeat);self.axes.setEnabled(not repeat);self.pick_axes.setEnabled(not repeat)

    def invalidate(self,*_):
        self.reviewed=None;self.apply.setEnabled(False);self.status.setText(ui('Входы изменились. Выполните новый предпросмотр.'));self.options()

    def choose_old(self):
        path=QFileDialog.getExistingDirectory(self,ui('Историческая копия / другое наблюдение'))
        if path:self.old.setText(path)

    def choose_axes(self):
        path=QFileDialog.getOpenFileName(self,ui('Проверенная опись осей CZI'),filter=ui('Опись (*.json)'))[0]
        if path:self.axes.setText(path)

    def work(self,fn,accept):
        if self.task:return
        for widget in [*self.fields,self.inspect,self.apply,self.adopt,self.close_button]:widget.setEnabled(False)
        self.started=time.monotonic();self.task=Task(fn,self);task=self.task
        task.done.connect(accept);task.failed.connect(self.failed)
        task.finished.connect(lambda:self.finished(task));task.start();self.pulse()

    def failed(self,message):
        self.reviewed=None;self.status.setText(ui('Согласование удержано: ')+str(message));self.apply.setEnabled(False)

    def finished(self,task):
        if self.task is task:self.task=None
        task.deleteLater()
        for widget in [*self.fields,self.inspect,self.adopt,self.close_button]:widget.setEnabled(True)
        self.options();self.destination.setEnabled(not S.managed(self.root));self.apply.setEnabled(bool(self.can_write and self.reviewed and self.reviewed['state']=='READY'))

    def pulse(self):
        if self.task:self.status.setText(ui('Проверка метаданных и сохранение · ')+str(int(time.monotonic()-self.started))+ui(' с. Интерфейс доступен.'))

    def preview(self):
        relation=self.relation.currentData();old_path=self.old.text();pid=self.canonical.currentData()
        author,reason=self.author.text(),self.reason.text();axes_path=self.axes.text();confirmed=self.confirm_subject.isChecked();root=self.root
        def run():
            require(relation in ('SAME_ACQUISITION','DIFFERENT_OBSERVATION'),'IDENTITY_CONFLICT',
                    ui('При другом образце или неопределённой связи объединение запрещено. Подключите отдельный проект либо уточните происхождение.'))
            require(old_path and author.strip() and reason.strip(),'IDENTITY_PROOF',ui('Укажите исходную копию, автора и основание.'))
            manager=M.read(root);current=I.snapshot(manager['projects'][pid]['directory']);old=I.snapshot(old_path)
            bio=manager['projects'][pid]['biological_unit_id']
            if relation=='SAME_ACQUISITION':
                axes=read_json(axes_path) if axes_path else I.axes_from_snapshots(old,current)
                proof=I.proof(old,current,bio,axes=axes,author=author,reason=reason)
            else:proof=I.observation_link(old,current,bio,author=author,reason=reason,owner_confirmed=confirmed)
            return S.preview(root,[proof])
        self.work(run,self.present)

    def present(self,value):
        self.reviewed=value
        esc=lambda v:html.escape(str(v))
        proofs=value['proofs'];after=value.get('after') or {}
        parts=['<h3>'+(ui('Согласование готово') if value['state']=='READY' else ui('Нужны уточнения'))+'</h3>',
            ui('<p>Потерянных ссылок: ')+esc(after.get('lost_refs',ui('не определено')))+
            ui('. Реальных n: ')+esc(value['before']['real_biological_n'])+' → '+esc(after.get('real_biological_n','?'))+
            ui('; виртуальных: ')+esc(value['before']['synthetic_units'])+' → '+esc(after.get('synthetic_units','?'))+'.</p>']
        for p in proofs:
            parts.append(ui('<p>Исторический UUID: ')+esc(p['source_project_id'])+'<br>Canonical: '+esc(p['canonical_project_id'])+
                ui('<br>Отношение: ')+esc(p['relationship'])+ui('<br>Сцен в исходной / рабочей описи: ')+str(len(p['old_snapshot']['scenes']))+' / '+str(len(p['current_snapshot']['scenes']))+'</p>')
        parts.append(ui('<h4>Наблюдения и факторы после согласования</h4>'))
        for pid,row in value['comparison']['membership']['projects'].items():
            parts.append('<p>'+esc(row['biological_unit_id'])+' · '+esc(pid)+'<br>Observation: '+esc(row['observation_id'])+
                         '<br>'+esc(I.assignment_text(value['comparison']['design'],row['values']))+'</p>')
        for conflict in value['conflicts']:parts.append('<p><b>'+esc(conflict['code'])+'</b>: '+esc(conflict['reason'])+'</p>')
        self.details.setHtml(join_text('', (parts)));self.status.setText(ui('Доказательства проверены. Можно сохранить.') if value['state']=='READY' else ui('Согласование удержано: конфликт не скрывается.'))

    def save(self):
        reviewed=self.reviewed;root=self.root;destination=Path(self.destination.text());author=self.author.text();reason=self.reason.text()
        if not reviewed or reviewed['state']!='READY':return
        def run():
            if S.managed(root):
                value=S.reconcile(root,reviewed['proofs'][0],expected_commit=reviewed['source_token'],author=author,reason=reason)
                target=root
            else:value=S.migrate(root,destination,reviewed,author=author,reason=reason);target=destination
            return dict(root=str(target),commit=value['id'],authority_epoch=value['authority_epoch'])
        self.work(run,self.saved)

    def saved(self,value):
        self.result_root=value['root'];self.root=Path(value['root']);self.reviewed=None;self.describe_authority()
        self.status.setText(ui('Сохранено · ')+value['commit'][:16]+' · epoch '+str(value['authority_epoch'])+'\n'+value['root'])
        self.rootChanged.emit(value['root']);self.apply.setEnabled(False)

    def closeEvent(self,event):
        if self.task:event.ignore();return
        self.timer.stop();super().closeEvent(event)

    def reject(self):
        if not self.task:self.timer.stop();super().reject()

    def busy(self):return self.task is not None


class AuthorityDialog(QDialog):
    """Explicit review of effects; no automatic server contact or job replay."""
    def __init__(self,root,parent=None):
        super().__init__(parent);self.root=Path(root);self.value=S.read(root);self.task=None
        self.saved_success=False
        self.setWindowTitle(ui('Перенос права записи реестра'));self.resize(700,420)
        layout=QVBoxLayout(self)
        info=QLabel(ui('Новая рабочая копия: ')+str(self.root)+ui('\nТекущий epoch: ')+str(self.value['authority_epoch'])+
            ui('\nЗарегистрированных запусков: ')+str(len(self.value['manager']['runs']))+
            ui('. Их замороженные входы сохраняются. Перенос не запускает и не останавливает вычисления.'));info.setWordWrap(True);layout.addWidget(info)
        self.quiet=QCheckBox(ui('Запись реестра на прежнем месте завершена'))
        self.reviewed=QCheckBox(ui('Я сверил действующие задания и их замороженные входы'))
        self.effects=QCheckBox(ui('Не осталось несверенных изменений реестра после обрыва связи'))
        for w in (self.quiet,self.reviewed,self.effects):layout.addWidget(w)
        form=QFormLayout();layout.addLayout(form);self.author=QLineEdit(getpass.getuser());self.reason=QLineEdit()
        form.addRow(ui('Автор'),self.author);form.addRow(ui('Основание переноса'),self.reason)
        self.status=QLabel();self.status.setWordWrap(True);layout.addWidget(self.status)
        row=QHBoxLayout();layout.addLayout(row);self.apply=QPushButton(ui('Применить новый epoch'));row.addWidget(self.apply)
        self.cancel=QPushButton(ui('Отмена'));self.cancel.clicked.connect(self.reject);row.addWidget(self.cancel)
        for w in (self.quiet,self.reviewed,self.effects):w.toggled.connect(self.options)
        self.author.textChanged.connect(self.options);self.reason.textChanged.connect(self.options)
        self.apply.clicked.connect(self.save);self.options()

    def options(self,*_):
        self.apply.setEnabled(not self.task and all(w.isChecked() for w in (self.quiet,self.reviewed,self.effects))
                              and bool(self.author.text().strip() and self.reason.text().strip()))

    def save(self):
        from .analysis_contracts import sealed
        request=sealed(dict(schema='compass.experiment-authority-transfer/1',expected_commit=self.value['id'],
            registry_quiescent=self.quiet.isChecked(),job_closures_reviewed=self.reviewed.isChecked(),
            pending_registry_effects=[] if self.effects.isChecked() else ['UNKNOWN'],owner_confirmed=True,
            author=self.author.text(),reason=self.reason.text()))
        root=self.root;self.task=Task(lambda:S.prepare_authority_transfer(root,request),self)
        self.apply.setEnabled(False);self.cancel.setEnabled(False);self.status.setText(ui('Сохраняется новый epoch…'))
        self.task.done.connect(self.saved);self.task.failed.connect(self.status.setText)
        self.task.finished.connect(self.finished);self.task.start()

    def finished(self):
        task=self.task;self.task=None;task.deleteLater();self.cancel.setEnabled(True);self.options()
        if self.saved_success:self.accept()

    def saved(self,_):self.saved_success=True

    def reject(self):
        if not self.task:super().reject()

    def closeEvent(self,event):
        if self.task:event.ignore()
        else:super().closeEvent(event)
