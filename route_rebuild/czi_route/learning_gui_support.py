"""Presentation-only controls for the training route.

Rows retain scientific identities and source values. Only the current page is
represented by Qt items; selection, filters and language are not compute events.
"""
from PySide6.QtCore import Qt, QSignalBlocker
from PySide6.QtWidgets import QHBoxLayout, QHeaderView, QAbstractItemView
from .qt_text import QLabel, QPushButton, QTableWidgetItem, text_value
from .ui_text import ui, diagnostic
from .ui_language import LanguageSelector, application_language

# Machine states remain unchanged in plans, receipts and UserRole. These are
# presentation aliases, not eligibility or numerical decisions.
LABELS = {
    'READY_METADATA': ui('Метаданные состава готовы'), 'WAIT_GT_OR_INDEPENDENCE': ui('Нужна GT или проверка независимости'),
    'PINNED_XY': ui('Закреплённый XY-профиль'), 'PINNED_ORTHOGONAL': ui('Закреплённый 3D-профиль'),
    'SYNTHETIC_FIXTURE': ui('Синтетический контроль исполнителя'),
    'READY': ui('Готово'), 'COMPLETE': ui('Завершён'), 'MEASURED': ui('Измерено'),
    'PENDING': ui('Готов к запуску'), 'RUNNING': ui('Выполняется'),
    'PREPARING': ui('Подготовка'), 'PARTIAL': ui('Частичный результат'),
    'PAUSED': ui('Пауза'), 'PAUSED_LIMIT': ui('Лимит исчерпан · состояние сохранено'),
    'PAUSED_DISK': ui('Недостаточно диска · состояние сохранено'),
    'CANCELLED': ui('Отменён'), 'FAILED': ui('Ошибка'),
    'FROZEN': ui('План закреплён · не запущен'),
    'INTERRUPTED': ui('Процесс остановлен · доступно продолжение'),
    'WAIT_RESOURCE': ui('Ресурс занят'), 'WAIT_CONNECTION': ui('Ожидается подключение'),
    'WAIT_RECEIVE': ui('Вычисление завершено · получение'), 'WAIT_RETURN': ui('Ожидается возврат'),
    'WAIT_RESULT': ui('Ожидается результат'), 'BLOCKED': ui('Нужны входы'),
    'WAIT_GT': ui('Нужна готовая GT'), 'WAIT_MODEL': ui('Нужна модель'),
    'WAIT_TRAIN': ui('Нужны TRAIN'), 'WAIT_FIT_PROFILE': ui('Нужен профиль TRAIN'),
    'WAIT_TRAIN_VALIDATION': ui('Нужны независимые внутренние TRAIN-folds'),
    'WAIT_CHECK_ROSTER': ui('Не закреплён полный состав CHECK'),
    'WAIT_Z_ASSEMBLY': ui('Ожидается Z-сборка'), 'WAIT_COMMON_Z': ui('Нужна общая Z-сборка'),
    'WAIT_ADMISSION': ui('Ожидается допуск'),
    'WAIT_COMPLETE_P10_CHECK': ui('Нужен полный CHECK с P10'),
    'WAIT_CHECK_INDEPENDENCE': ui('Не подтверждена независимость CHECK'),
    'WAIT_CHECK_EXECUTION_LINK': ui('Нужен совместимый исполнитель CHECK'),
    'WAIT_MODEL_ARTIFACT': ui('Нужен файл модели'),
    'WAIT_CHANNEL_RELEASE': ui('Ожидается выпуск канала'),
    'WAIT_ACQUISITION_DOMAIN': ui('Требуется подтвердить совместимость съёмки'),
    'NO_INNER_GAIN': ui('Нет прироста по TRAIN · новой модели нет'),
    'FINAL_MODEL_READY': ui('Итоговая модель готова'),
    'NOT_RETURNED': ui('Результат не получен'), 'NOT_APPLICABLE': ui('Не применимо'),
    'ARCHIVED_PLAN_ONLY': ui('Сохранён только план · выполнение недоступно'),
    'ORIGIN_UNAVAILABLE': ui('Исходный запуск недоступен'),
    'LOCAL_PLAN_VERIFIED': ui('Локальный план проверен'),
    'WAIT_TERMINAL_RECONCILIATION': ui('Расчёт закончен · сверить результат'),
    'OUTCOME_UNKNOWN': ui('Состояние сервиса неизвестно'),
    'WEIGHTS_MISSING_OR_CHANGED': ui('Веса отсутствуют или изменены'),
    'LEARNING_STALE_SOURCE': ui('Исходная W/GT изменилась или недоступна'),
    'LEARNING_DRAFT_CHANGED': ui('Аннотация обновлена'),
    'CHECK_FAILED': ui('Ошибка проверки'), 'VALID_EMPTY': ui('Пустая GT · просмотрена'),
    'ANCESTRY_UNKNOWN': ui('Происхождение подтверждено не полностью'),
    'KNOWN': ui('Подтверждена'), 'UNKNOWN': ui('Неизвестно'),
    'NOT_RUN': ui('Не выполнялось'), 'OFFLINE': ui('Автономный просмотр'),
    'ENGINEERING_PASS': ui('Инженерная проверка пройдена'),
    'ADMITTED': ui('Допущено'), 'HELD': ui('Не готово'),
    'SEPARATE_GENERATION': ui('Отдельная редакция'),
    'SYNTHETIC_ENGINE_FIXTURE': ui('Синтетический контроль исполнителя'),
    'FIT_SIDE': ui('Только fit TRAIN'), 'LEGACY_PROFILE': ui('Сохранённый профиль прежнего рецепта'),
    'LEGACY_FIXED50': ui('Историческое · 50 эпох'), 'LEGACY_3D_ADAPTIVE': ui('Прежний адаптивный 3D · два TRAIN'),
    'Z_COMPARE_TRAIN':ui('Сравнение методов по TRAIN'),'BASELINE':ui('Исходная оценка TRAIN'),'VALIDATE_PAIR':ui('Оценка TRAIN'),
    'SAVE_GPU_CHECKPOINT':ui('Сохранение состояния'),
    'TRAIN_XY':ui('Обучение XY'),'TRAIN_SELECTION': ui('Выбор дозы'), 'VERIFYING': ui('Проверка'),
    'WAIT_TRAIN_ROSTER': ui('Нужен объявленный состав TRAIN'),
    'CATALOG_ROSTER_CONFLICT': ui('Конфликт редакций источника'),
    'TRAIN_CHECK_OVERLAP': ui('TRAIN и CHECK пересекаются'),
    'DUPLICATE_ACQUISITION': ui('Повторная съёмка'),
    'TRAIN_OVERLAP': ui('Пересечение с TRAIN'),
    'REPEAT_CHECK_REGION': ui('Повторная область CHECK'),
    'MODEL_NOT_RETURNED': ui('Результат не получен'),
    'ADAPTIVE_XY': ui('Адаптивное обучение'),
    'FIXED_100': ui('Фиксированное · 100 эпох'), 'FIXED_50': ui('Историческое · 50 эпох'),
    'ADAPTIVE': ui('Адаптивное обучение'), 'APPLICATION': ui('Обработка сцен'),'APPLY':ui('Обработка сцен'),'PROJECT':ui('Обработка сцен'),
    'COMMON_FROZEN': ui('Общий закреплённый комплект'), 'LOCAL': ui('Локальная Ubuntu'),
    'REMOTE': ui('Удалённый сервер'), 'SYNTHETIC': ui('Синтетика'), 'REAL': ui('Реальные данные'),
    'ANALYTICAL': ui('SYN · аналитическая проверка, без Cellpose'),
    'FULL_CPSAM': ui('Полный Cellpose'), 'ORTHOGONAL': ui('3D · ортогональные сечения'),
    'FINAL': ui('Итоговое обучение'), 'INNER': ui('Внутренняя проверка TRAIN'),
    'TRAIN_VALIDATION': ui('Оценка TRAIN'), 'CHECK': 'CHECK',
    'TRAIN': 'TRAIN', 'XY': 'XY', 'CHECK_3D': ui('Объёмная оценка CHECK'),
    'XY_INFERENCE': ui('Послойная сегментация'),
    'CHECKPOINT_SAVED': ui('Состояние сохранено'),
    'PROJECT_MASK_READY': ui('Готова маска проекта'),
}

# Display the original XY protocol modes without rewriting archived model cards.
LABELS['FINETUNE_XY_ADAPTIVE'] = LABELS['ADAPTIVE']
LABELS['FINETUNE_XY_FIXED_100'] = LABELS['FIXED_100']


def label(value):
    if value is None or value == '':
        return '—'
    if not isinstance(value,str):
        return ui('Состояние: {0}',str(value))
    if value in ('BASE','PARENT','CHILD','G0','G1','U0','AP50','AP75','P10'):
        return value
    return LABELS.get(value, ui('Состояние: {0}',str(value)))


# Reasons may arrive as exact strings from earlier committed reports.
KNOWN_REASONS={text:text for text in (
    ui('Выберите ранее замороженный комплект сборки. CHECK не подбирает метод.'),
    ui('Объёмная сборка не получена.'),
    ui('Связь исходных GT ID между Z не подтверждена.'),
    ui('Опубликованные результаты относятся к прежним входам.'),
    ui('Нет зарегистрированной готовой CHECK GT.'),
    ui('CHECK пересекает TRAIN или повторную область.'),
    ui('Не закреплён полный состав CHECK.'),
    ui('Нет общего эталона P10.'),
    ui('Нет объявленного состава CHECK: выберите/разметьте проверочные стеки.'),
    ui('В коллекции отсутствует выбранный канал.'),
    ui('Объявленная модель канала отсутствует в коллекции.'),
    ui('Ресурс занят другим обучением.'),
    ui('Состояние сохранено. Продолжение выполняется явно.'),
    ui('Нет объявленного состава CHECK.'),
    ui('Исходное задание отменено на сервере.'),
    ui('CHECK этого канала не выполнялся.'),
    ui('Единица ещё не получена.'),
    ui('Нет закреплённой W/GT выбранного CHECK.'),
    ui('Финальная модель ещё не закреплена.'),
    ui('Сначала получите XY-предсказания CHECK.'),
    ui('Перенесено сохранённое состояние. Автоматического продолжения нет.'),
    ui('Нет допустимого победителя для каждого выбранного канала.'),
    ui('Нет подтверждённого состава TRAIN.'),
)}

def reason(value):
    if isinstance(value, dict):
        detail = value.get('message') or value.get('reason') or value.get('code')
        return reason(detail)
    if not value:
        return ''
    if isinstance(value,str) and value in KNOWN_REASONS:return KNOWN_REASONS[value]
    if isinstance(value, str) and value in LABELS:
        return LABELS[value]
    if isinstance(value, str) and value.replace('_','').isalnum() and value.isupper():
        return ui('Код причины: {0}', value)
    return diagnostic(value)


def language_bar(window, layout):
    """Explicit switching in the current window; Qt translates in-place."""
    window.setProperty('compassLiveTranslation', True)
    row = QHBoxLayout()
    row.setContentsMargins(0,0,0,0)
    row.addStretch(1)
    selector = LanguageSelector(application_language())
    row.addWidget(selector)
    layout.addLayout(row)
    return selector


def bounded_header(table, stretch=None):
    # Qt ResizeToContents scans the column and prevents user resizing:
    # https://doc.qt.io/qtforpython-6/PySide6/QtWidgets/QHeaderView.html
    h=table.horizontalHeader()
    h.setSectionResizeMode(QHeaderView.Interactive)
    h.setDefaultSectionSize(144)
    h.setMinimumSectionSize(64)
    if stretch is not None:
        h.setSectionResizeMode(stretch,QHeaderView.Stretch)
    table.verticalHeader().setSectionResizeMode(QHeaderView.Fixed)
    table.verticalHeader().setDefaultSectionSize(27)


def cell(value):
    text='—' if value is None else text_value(value)
    item=QTableWidgetItem(text)
    item.setToolTip(text)
    return item


def result_key(row):
    # Pending and accepted entries have the same logical identity; update a
    # selected result by its identity, never the ordinal of another generation.
    return (row.get('source_id') or row.get('seat') or row.get('project_id'),
            row.get('scene_id'),row.get('target'),row.get('variant'))


class PageRows:
    """Bound the item construction and translation work to one visible page.

    The full roster is kept in records; this is not truncation, nor a compute
    filter. All Qt mutations occur on the GUI thread. QSignalBlocker preserves
    the caller's prior signal state.
    https://doc.qt.io/qtforpython-6/PySide6/QtCore/QSignalBlocker.html
    """
    def __init__(self, table, layout, *, key, cells, changed=lambda:None, size=60):
        self.table=table
        self.key=key
        self.cells=cells
        self.changed=changed
        self.size=size
        self.records=[]
        self.visible=[]
        self.page=0
        self.selected_key=None
        self.rendering=False
        bounded_header(table,table.columnCount()-1)
        table.setSelectionBehavior(QAbstractItemView.SelectRows)
        table.setEditTriggers(QAbstractItemView.NoEditTriggers)
        row=QHBoxLayout()
        layout.addLayout(row)
        self.prev=QPushButton(ui('Предыдущая страница'))
        self.next=QPushButton(ui('Следующая страница'))
        self.count=QLabel()
        row.addWidget(self.prev);row.addWidget(self.count,1);row.addWidget(self.next)
        self.prev.clicked.connect(lambda:self.move(-1))
        self.next.clicked.connect(lambda:self.move(1))
        table.currentCellChanged.connect(self.remember)
        self.draw()

    def record(self,index=None):
        i=self.table.currentRow() if index is None else index
        return self.visible[i] if 0<=i<len(self.visible) else None

    def remember(self,*_):
        if not self.rendering:
            record=self.record()
            self.selected_key=self.key(record) if record is not None else None

    def set(self,records,*,preserve=True):
        if not preserve:self.selected_key=None;self.page=0
        self.records=list(records)
        if self.selected_key is not None:
            selected=next((i for i,r in enumerate(self.records) if self.key(r)==self.selected_key),None)
            if selected is not None:self.page=selected//self.size
            else:self.selected_key=None
        self.draw()

    def move(self,direction):
        self.selected_key=None
        self.page+=direction
        self.draw()

    def draw(self):
        self.page=max(0,min(self.page,max(0,(len(self.records)-1)//self.size)))
        start=self.page*self.size
        self.visible=self.records[start:start+self.size]
        self.rendering=True
        self.table.setUpdatesEnabled(False)
        try:
            with QSignalBlocker(self.table):
                self.table.clearContents()
                self.table.clearSelection()
                self.table.setRowCount(len(self.visible))
                self.table.setCurrentCell(-1,-1)
                selected=None
                for i,row in enumerate(self.visible):
                    for j,value in enumerate(self.cells(row)):
                        self.table.setItem(i,j,value if isinstance(value,QTableWidgetItem) else cell(value))
                    if self.selected_key is not None and self.key(row)==self.selected_key:
                        selected=i
                if selected is not None:self.table.selectRow(selected)
            self.count.setText(ui('Строки {0}–{1} из {2}',start+1 if self.visible else 0,start+len(self.visible),len(self.records)))
            self.prev.setEnabled(self.page>0)
            self.next.setEnabled(start+len(self.visible)<len(self.records))
        finally:
            self.table.setUpdatesEnabled(True)
            self.rendering=False
        self.changed()
