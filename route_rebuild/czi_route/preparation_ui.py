"""User controls and read-only acquired-plane inspection for P05 generations."""

from .ui_text import ui, diagnostic
from pathlib import Path

from PySide6.QtCore import Qt, QTimer, Signal
from PySide6.QtWidgets import QHBoxLayout, QSlider, QVBoxLayout
from .qt_text import QComboBox, QDialog, QLabel, QPushButton, QWidget

from .core import RouteError, TARGETS
from .preparation_run import STAGES, ROLES, inspect_run, read, read_stage

STATE_NAMES = {'PENDING':ui('Подготовлено к запуску'),'RUNNING':ui('Выполняется'),'PAUSED':ui('Приостановлено'),
               'CANCELLED':ui('Отменено'),'INTERRUPTED':ui('Прервано: требуется явное продолжение'),
               'FAILED':ui('Ошибка'),'BLOCKED':ui('Входы изменились: нужна новая версия'),'COMPLETE':ui('Готово')}
STAGE_NAMES = dict(zip(STAGES,[ui('Калиброванный вход R'),'SPITFIR · D','Gaussian XY · G',ui('Мягкое согласование Z · W'),
                            ui('Шкала просмотра N'),'MCLAHE · M/V',ui('Однократное XY512')]))
CHANNEL_NAMES = dict(zip(TARGETS,['AF488','AF647','DAPI']))


def saved_stages(directory):
    """Inventory only. Actual pixels and dependency hashes are checked on open."""
    return [{'target':target,'stage':stage} for target in TARGETS for i,stage in enumerate(STAGES)
            if all((Path(directory)/'stages'/target/(str(i+1)+'-'+stage)/name).is_file()
                   for name in ['manifest.json','commit.json',*(role+'.npy' for role in ROLES[stage])])]


class NativeStageDialog(QDialog):
    def __init__(self, directory, plan_sha, parent=None):
        super().__init__(parent)
        from .image_view import PhysicalImage
        self.directory, self.plan_sha = Path(directory),plan_sha
        self.array = self.entry = None
        self.setWindowTitle(ui('Сохранённые стадии подготовки · только просмотр'))
        self.setAttribute(Qt.WA_DeleteOnClose,True)
        self.resize(1080,820)
        layout = QVBoxLayout(self)
        self.roles = QComboBox()
        inspect_run(self.directory,plan_sha)
        for item in saved_stages(self.directory):
            for role in ROLES[item['stage']]:
                self.roles.addItem(CHANNEL_NAMES[item['target']]+' · '+STAGE_NAMES[item['stage']]+' · '+role,
                                   (item['target'],item['stage'],role))
        layout.addWidget(self.roles)
        self.note = QLabel();self.note.setWordWrap(True);self.note.setTextInteractionFlags(Qt.TextSelectableByMouse)
        layout.addWidget(self.note)
        self.image = PhysicalImage();layout.addWidget(self.image,1)
        line = QHBoxLayout();self.z = QSlider(Qt.Horizontal);self.position = QLabel()
        line.addWidget(self.z,1);line.addWidget(self.position);layout.addLayout(line)
        close = QPushButton(ui('Закрыть'));close.clicked.connect(self.accept);layout.addWidget(close)
        self.roles.currentIndexChanged.connect(self.load_selected);self.z.valueChanged.connect(self.render)
        self.load_selected()

    def load_selected(self):
        self.array = self.entry = None;self.image.clear_image();self.position.clear()
        selected = self.roles.currentData()
        if selected is None:
            self.note.setText(ui('Завершённых стадий пока нет. Частичные файлы не используются.'));self.z.setEnabled(False)
            return
        try:
            self.array,self.entry = read_stage(self.directory,self.plan_sha,*selected)
            entry=self.entry;self.z.setEnabled(True);self.z.setRange(0,len(entry['source_z'])-1)
            self.note.setText(ui('{0} · ZYX float32 · {1} · шаг Z/Y/X: {2} мкм.\nПриобретённые Z; XY512 преобразований: {3}. Диапазон слоя отображается по общей шкале стадии.\nN/M/V служат просмотру; модельная нормализация не выполняется. Источник и маски не изменяются.',
                                  (entry['shape']), (entry['units']), (entry['spacing_zyx_um']), (entry['xy_transform_count'])))
            self.render()
        except Exception as error:
            self.array=self.entry=None;self.z.setEnabled(False);self.note.setText(ui('Стадия недоступна: ')+diagnostic(error))

    def render(self):
        if self.array is None:return
        i=self.z.value();e=self.entry
        interval=(0,1) if e['units']=='PRESENTATION_0_1' else (e['min'],e['max'])
        self.image.display(self.array[i],e['spacing_zyx_um'][1:],interval)
        self.position.setText(ui('Исходный Z {0} · {1}/{2}', (e['source_z'][i] + 1), (i + 1), (len(e['source_z']))))


class PreparationRunsPanel(QWidget):
    resumeRequested = Signal(object)
    controlRequested = Signal(object)
    failed = Signal(object)

    def __init__(self):
        super().__init__()
        self.project = self.scene_id = None
        self.busy = False
        layout = QVBoxLayout(self);layout.setContentsMargins(0,0,0,0)
        line = QHBoxLayout();self.runs=QComboBox();line.addWidget(self.runs,1)
        self.pause=QPushButton(ui('Пауза после стадии'));self.resume=QPushButton(ui('Продолжить'))
        self.cancel=QPushButton(ui('Отменить версию'));self.view=QPushButton(ui('Сохранённые стадии…'))
        for b in [self.pause,self.resume,self.cancel,self.view]:line.addWidget(b)
        layout.addLayout(line)
        self.summary=QLabel(ui('Подготовка сохраняет нативные стадии отдельно для каждого канала.'))
        self.summary.setWordWrap(True);self.summary.setTextInteractionFlags(Qt.TextSelectableByMouse);layout.addWidget(self.summary)
        self.runs.currentIndexChanged.connect(self.refresh_status)
        self.pause.clicked.connect(lambda:self.controlRequested.emit({'record':self.selected(),'intent':'PAUSE'}))
        self.cancel.clicked.connect(lambda:self.controlRequested.emit({'record':self.selected(),'intent':'CANCEL'}))
        self.resume.clicked.connect(lambda:self.resumeRequested.emit(self.selected()))
        self.view.clicked.connect(self.show_stages)
        self.timer=QTimer(self);self.timer.setInterval(750);self.timer.timeout.connect(self.refresh_status);self.timer.start()
        self.refresh_status()

    def selected(self):
        return self.project.get('preparation_run',self.runs.currentData()) if self.project and self.project.db is not None and self.runs.currentData() else None

    def set_context(self,project,scene_id):
        old=self.runs.currentData() if project is self.project and scene_id==self.scene_id else None
        self.project,self.scene_id=project,scene_id
        records=sorted([r for r in project.list('preparation_run') if r['scene_key']==scene_id],key=lambda r:r['created_at']) if project and scene_id else []
        self.runs.blockSignals(True);self.runs.clear()
        for r in records:self.runs.addItem(ui('Подготовка · ')+r['id'][:8],r['id'])
        index=self.runs.findData(old)
        if index<0 and project and scene_id:
            applied=project.get('prepared',scene_id) or {}
            index=self.runs.findData(applied.get('generation_id'))
        self.runs.setCurrentIndex(index if index>=0 else len(records)-1)
        self.runs.blockSignals(False);self.refresh_status()

    def select(self,record):
        self.set_context(self.project,self.scene_id)
        self.runs.setCurrentIndex(self.runs.findData(record['id']));self.refresh_status()

    def set_busy(self,busy):
        self.busy=busy;self.refresh_status()

    def refresh_status(self,*_):
        self.runs.setEnabled(not self.busy)
        record=self.selected()
        if not record:
            for b in [self.pause,self.resume,self.cancel,self.view]:b.setEnabled(False)
            self.summary.setText(ui('Нет версий с сохранением стадий. «Новая версия подготовки» создаст отдельный расчёт; прежние W/V сохранятся.'))
            return
        try:
            directory=self.project.directory/record['path'];s=inspect_run(directory,record['plan_sha256'])
            state=s['state'];n=len(saved_stages(directory));verified=len(s.get('completed_stages',[]))
            text=STATE_NAMES.get(state,state)+ui(' · сохранено стадий {0}/{1} · ', (n), (s['expected_stages']))+record['id'][:8]
            if n!=verified:text+=ui(' · проверено в этой попытке: {0}; сохранённые стадии проверяются при чтении', (verified))
            if self.busy and state not in ('COMPLETE','CANCELLED'):
                intent=read(directory/'control.json')['intent']
                if intent=='PAUSE':text+=ui(' · пауза запрошена: сохраняется текущая стадия')
                if intent=='CANCEL':text+=ui(' · отмена запрошена: незавершённая стадия не публикуется')
            if s.get('error'):text+='\n'+s['error'].get('message',ui('Ошибка подготовки'))
            if state=='COMPLETE':text+=ui('\nВерсия подготовки · нативные стадии и публикация: ')+str(directory)
            prepared=self.project.get('prepared',self.scene_id)
            if prepared and prepared.get('generation_id')!=record['id']:
                current=ui('версия ')+prepared['generation_id'][:8] if prepared.get('generation_id') else ui('сохранённый импорт или прежняя подготовка')
                text+=ui('\nТекущие W/V: ')+current+ui('. Выбранная версия не применена.')
            self.summary.setText(text)
            self.pause.setEnabled(self.busy and state=='RUNNING')
            self.cancel.setEnabled(state in ('PENDING','RUNNING','PAUSED','INTERRUPTED','FAILED','BLOCKED'))
            adopt=state=='COMPLETE' and (not prepared or prepared.get('generation_id')!=record['id'])
            self.resume.setText(ui('Применить готовый результат') if adopt else ui('Продолжить'))
            self.resume.setEnabled(not self.busy and (state in ('PENDING','PAUSED','INTERRUPTED','FAILED') or adopt))
            self.view.setEnabled(n>0 and not self.busy)
        except Exception as error:
            for b in [self.pause,self.resume,self.cancel,self.view]:b.setEnabled(False)
            self.summary.setText(ui('Не удалось прочитать версию: ')+diagnostic(error))

    def show_stages(self):
        record=self.selected()
        if record:
            try:NativeStageDialog(self.project.directory/record['path'],record['plan_sha256'],self).exec()
            except Exception as error:self.failed.emit(error)

    def closeEvent(self,event):
        self.timer.stop();self.project=None
        super().closeEvent(event)
