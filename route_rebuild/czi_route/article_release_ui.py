"""Publish and reopen a four-animal edition from the experiment workbench."""
from pathlib import Path
from PySide6.QtCore import QSettings, Qt, QUrl
from PySide6.QtGui import QDesktopServices
from PySide6.QtWidgets import QGridLayout, QHBoxLayout, QVBoxLayout,QProgressBar

from . import article_release as A
from .article_release_worker import run as worker_request
from .article_release_render import OPTIONS, DEFAULTS
from .article_release_panels import LABELS
from .article_domain_ui import combo, fill, options as domain_options
from .experiment_qt import Work, button, table
from .qt_text import QCheckBox,QDialog,QFileDialog,QLabel,QWidget
from .ui_language import LanguageSelector, application_language
from .ui_text import ui, diagnostic


class ReleaseDialog(QDialog):
    def __init__(self,root,supplement,owner):
        super().__init__(owner)
        self.root,self.supplement=Path(root),supplement
        self.worker=self.numeric=self.publication=self.book=None
        self.setObjectName('articleRelease')
        self.setWindowTitle(ui('Выпуск отчётов'))
        self.setProperty('compassLiveTranslation',True)
        self.resize(980,670)
        layout=QVBoxLayout(self)
        top=QHBoxLayout()
        layout.addLayout(top)
        self.publish=button(ui('Выпустить отчёты…'),self.generate,top,'publishArticle')
        self.reopen=button(ui('Открыть сохранённый выпуск…'),self.choose,top,'openArticleEdition')
        self.stop=button(ui('Отменить'),lambda:self.worker and self.worker.cancel.set(),top)
        top.addStretch()
        self.language=LanguageSelector(application_language())
        top.addWidget(self.language)
        self.controls=QWidget()
        layout.addWidget(self.controls)
        form=QGridLayout(self.controls)
        self.subjects=QHBoxLayout()
        form.addLayout(self.subjects,0,0,1,4)
        self.inputs_ready=False
        self.checks={}
        self.filters={}
        labels=[ui('Маркер'),ui('Опора'),ui('Область'),ui('Состав сцен'),ui('Пространство признаков'),
                ui('Выпуск моделей'),ui('Шкала интенсивности')]
        labels_by_value={**domain_options(),'ALL':ui('Все'),'QC':ui('После QC'),'LOCAL':ui('Локальный'),'COMMON':ui('Общий'),
            'RANK':ui('Внутрипроектный процентиль'),'NATIVE':ui('Native RAW по режимам'),'CALIBRATED':ui('Калиброванная'),
            'MORPHOLOGY':ui('Морфология'),'MORPHOLOGY_PLUS_RELATIVE_PERCENTILE':ui('Морфология и процентиль')}
        for i,(key,options) in enumerate(OPTIONS.items()):
            w=combo('release_'+key,[(x,labels_by_value.get(x,LABELS.get(x,x))) for x in options])
            w.setCurrentIndex(w.findData(DEFAULTS[key]))
            self.filters[key]=w
            form.addWidget(QLabel(labels[i]),1+i//2,2*(i%2))
            form.addWidget(w,1+i//2,2*(i%2)+1)
        self.note=QLabel(ui('Выберите проекты и условия сравнительного отчёта.'))
        self.note.setWordWrap(True)
        layout.addWidget(self.note)
        self.bar=QProgressBar()
        layout.addWidget(self.bar)
        self.grid=table((ui('Отчёт'),ui('Поля'),ui('Приложения')))
        self.grid.setObjectName('articleReports')
        layout.addWidget(self.grid,1)
        bottom=QHBoxLayout()
        layout.addLayout(bottom)
        self.html=button(ui('Открыть HTML'),lambda:self.show_file('html'),bottom)
        self.pdf=button(ui('Открыть PDF'),lambda:self.show_file('pdf'),bottom)
        self.atlas=button(ui('Поля и исходные ID'),lambda:self.show_file('atlas'),bottom)
        self.pack=button(ui('Сохранить ZIP…'),self.export_zip,bottom)
        bottom.addStretch()
        self.preferences=QSettings('COMPASS','article-releases')
        self.last_key='edition/'+str(self.root.resolve()).replace('/','_')+'/'+str(supplement)
        self.manager=application_language()
        self.manager.language_changed.connect(self.refresh)
        self.stop.setEnabled(False)
        self.bar.hide()
        self.scope=[]
        self.buttons()
        state=owner.state
        geometry=state.get('article_domain_heads',{}).get(supplement)
        self.ready=bool(geometry and state.get('article_profile_heads',{}).get(state.get('article_photometry_heads',{}).get(geometry))
                        and state.get('article_cumulative_heads',{}).get(state.get('article_technical_heads',{}).get(geometry)))
        if self.ready:
            def read(stop,progress):
                _,records=A.sources(self.root,supplement,verify=False)
                return sorted(records['F03']['projects'],key=lambda a:(records['F05']['weeks'].get(a) or 0,a))
            self.note.setText(ui('Проверка файлов…'))
            self.work(read,self.set_projects)
        else:
            self.publish.setEnabled(False)
            self.note.setText(ui('Для нового выпуска требуются согласованные F03–F07. Сохранённый выпуск можно открыть.'))

    def set_projects(self,names):
        self.inputs_ready=True
        self.show_projects(names)
        self.note.setText(ui('Выберите проекты и условия сравнительного отчёта.'))

    def show_projects(self,names):
        for name in names:
            if name not in self.checks:
                cb=QCheckBox(name)
                cb.setChecked(True)
                self.subjects.addWidget(cb)
                self.checks[name]=cb
                cb.toggled.connect(self.buttons)
        self.buttons()

    def buttons(self,*_):
        busy=self.worker is not None
        self.publish.setEnabled(self.inputs_ready and not busy and len([w for w in self.checks.values() if w.isChecked()])>=2)
        self.reopen.setEnabled(not busy)
        self.controls.setEnabled(not busy)
        self.stop.setEnabled(busy)
        for w in (self.html,self.pdf,self.atlas,self.pack):
            w.setEnabled(self.book is not None and not busy)

    def work(self,call,accept):
        if self.worker:
            return
        task=Work(call,self)
        self.worker=task
        self.buttons()
        self.bar.setRange(0,0)
        self.bar.show()
        result={}
        task.result.connect(lambda v:result.update(value=v),Qt.QueuedConnection)
        task.failed.connect(lambda e:result.update(error=e),Qt.QueuedConnection)
        def update(n,total,phase):
            self.bar.setRange(0,total)
            self.bar.setValue(n)
            if phase.startswith('F08_VERIFY'):
                _,_,file=phase.partition(' ')
                self.note.setText(ui('Проверка файлов отчёта…')+f' {n}/{total} · '+file)
            else:
                self.note.setText(ui('Подготовка отчёта · {0}',phase))
        task.progress.connect(update,Qt.QueuedConnection)
        def finished():
            self.worker=None
            self.bar.hide()
            task.deleteLater()
            if 'value' in result:
                accept(result['value'])
            else:
                self.note.setText(diagnostic(result['error']) if 'error' in result else ui('Операция прервана'))
            self.buttons()
        task.finished.connect(finished,Qt.QueuedConnection)
        task.start()

    def generate(self):
        base=QFileDialog.getExistingDirectory(self,ui('Папка для выпуска отчётов'))
        if not base:
            return
        options={k:w.currentData() for k,w in self.filters.items()}
        options['animals']=[a for a,w in self.checks.items() if w.isChecked()]
        req=dict(operation='publish',root=str(self.root),supplement=self.supplement,folder=base,options=options)
        self.note.setText(ui('Подготовка отчёта'))
        self.work(lambda stop,progress:worker_request(req,stop,progress),self.accepted_edition)

    def export_zip(self):
        dest=QFileDialog.getExistingDirectory(self,ui('Папка для выпуска отчётов'))
        if dest and self.publication:
            self.note.setText(ui('Подготовка отчёта'))
            req=dict(operation='export',edition=str(self.publication),folder=dest)
            self.work(lambda stop,progress:worker_request(req,stop,progress),
                      lambda file:self.note.setText(ui('Файл готов · {0}',str(file))))

    def choose(self):
        from .article_release_viewer import choose_edition
        folder=choose_edition(self,self.preferences.value(self.last_key,''))
        if folder is not None:
            self.note.setText(ui('Проверка файлов отчёта…'))
            req=dict(operation='open',folder=str(folder))
            self.work(lambda stop,progress:worker_request(req,stop,progress),self.accepted_edition)

    def accepted_edition(self,result):
        location,self.book=result
        self.publication=Path(location)
        self.preferences.setValue(self.last_key,str(self.publication))
        self.numeric=self.publication.parent/self.book['snapshot']
        if not self.inputs_ready:
            self.show_projects([r['scope'] for r in self.book['reports'] if r['language']=='ru' and r['scope']!='EXPERIMENT'])
        for key,w in self.filters.items():
            w.setCurrentIndex(w.findData(self.book['options'][key]))
        for name,w in self.checks.items():
            w.setChecked(name in self.book['options']['animals'])
        self.refresh()

    def refresh(self,*_):
        if not self.book:
            return
        old=self.grid.currentRow()
        self.scope=[r for r in self.book['reports'] if r['language']==self.manager.language]
        fill(self.grid,[(ui('Сравнение животных') if r['scope']=='EXPERIMENT' else r['scope'],
                         r['fields'],len(r['panels'])) for r in self.scope])
        self.grid.selectRow(old if 0<=old<len(self.scope) else len(self.scope)-1)
        self.note.setText(ui('Выпуск готов. Численный снимок · {0}',self.book['snapshot'][:16]))

    def show_file(self,kind):
        i=self.grid.currentRow()
        if self.book and 0<=i<len(self.scope):
            row=self.scope[i]
            file=(self.publication/'atlas'/('index-'+row['language']+'.html') if kind=='atlas' else self.publication/row[kind])
            url=QUrl.fromLocalFile(str(file))
            if kind=='atlas':
                from PySide6.QtCore import QUrlQuery
                q=QUrlQuery()
                if row['scope']=='EXPERIMENT':
                    options=self.book['options']
                    q.addQueryItem('animal',options['animals'][0])
                    if options['target']!='ALL':
                        q.addQueryItem('target',options['target'])
                else:
                    q.addQueryItem('animal',row['scope'])
                url.setQuery(q)
            from .article_release_viewer import open_document
            self.viewer=open_document(self,url,kind,row['scope'])
            if self.viewer is None and not QDesktopServices.openUrl(url):
                self.note.setText(ui('Файл готов · {0}',str(file)))

    def language_change_blocked(self):
        return self.worker is not None

    def reject(self):
        if self.worker:
            self.worker.cancel.set()
        else:
            super().reject()

    def closeEvent(self,event):
        if self.worker:
            self.worker.cancel.set()
            event.ignore()
        else:
            super().closeEvent(event)
