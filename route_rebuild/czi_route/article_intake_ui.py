"""Offline receipt viewer for one accepted set of article measurements."""
from PySide6.QtWidgets import QVBoxLayout
from .qt_text import QDialog, QLabel, QPlainTextEdit, QTabWidget, QTableWidgetItem
from .experiment_qt import table
from .ui_text import ui, join_text


def role_names():
    return dict(RAW=ui('Исходный CZI'), W=ui('Обработанный стек W'), RECIPE=ui('Рецепт обработки'),
                GT=ui('Объёмная GT'), WEIGHTS=ui('Веса моделей'), XY=ui('Послойные маски XY'),
                SUPPORT=ui('Маска наблюдаемой области'), BACKGROUND=ui('Фон измерен хотя бы для одного объекта поля'),
                HISTORY=ui('История моделей'), LOGITS=ui('Логиты XY'), W_CHECK=ui('Входы CHECK'),
                **{'3D':ui('Объёмные маски')})


def filled(headers, values, name):
    widget = table(headers)
    widget.setObjectName(name)
    widget.verticalHeader().hide()
    widget.setRowCount(len(values))
    for i,row in enumerate(values):
        for j,item in enumerate(row):
            widget.setItem(i,j,QTableWidgetItem(item if isinstance(item,str) else str(item)))
    widget.resizeColumnsToContents()
    return widget


class ResultDialog(QDialog):
    def __init__(self, data, extra, units, parent):
        super().__init__(parent)
        self.setWindowTitle(ui('Принятые результаты расчёта'))
        self.setObjectName('articleReceipt')
        self.resize(840,570)
        layout = QVBoxLayout(self)
        msg = QLabel(ui('Поля: {0} · Поканальные записи: {1} · Проекты: {2}',
                        data['fields'], data['units'], len(data['projects'])))
        msg.setWordWrap(True)
        layout.addWidget(msg)
        tabs = QTabWidget()
        layout.addWidget(tabs)
        coverage = data['coverage']
        names = role_names()
        rows = [(label, coverage[k]['available'],coverage[k]['expected'],
                 coverage[k]['expected']-coverage[k]['available']) for k,label in names.items()]
        tabs.addTab(filled((ui('Вход'),ui('Доступно локально'),ui('Всего'),ui('Отсутствует')),
                           rows,'articleCoverage'),ui('Доступность файлов'))
        details = QPlainTextEdit(readOnly=True)
        details.setObjectName('articleReceiptDetails')
        disk = data['disk']
        lines = [ui('Редакция: {0}',data['id']), ui('Источник: {0}',data['producer']),
                 ui('Размер комплекта: {0} МиБ · расчётный пик: {1} МиБ',
                    round(disk['accepted']/1024**2,1),round(disk['peak']/1024**2,1))]
        for a,p in data['projects'].items():
            lines.append(ui('{0} · {1} полей · UUID {2} · снимок {3}',a,p['scenes'],p['project_id'],p['numeric_id']))
        if data['tables']:
            t = data['tables']
            lines.append(ui('Полевые таблицы: {0}/{1} · программа {2}',t['fields'],t['expected'],t['program_sha256']))
            for name, row in sorted(t['tables'].items()):
                lines.append(ui('{0} · строк: {1}',name,row['rows']))
            for key, row in sorted(t['object_coverage'].items()):
                if 'background_observed' in row:
                    lines.append(ui('Фон по объектам · {0}: {1}/{2}',key,row['background_observed'],row['objects']))
        actions = dict(REUSE_TABLE=ui('Таблицы с подтверждёнными источниками'),
                       REMEASURE_MASK=ui('Измерить по сохранённой маске'),REASSEMBLE_XY=ui('Собрать объём из XY'),
                       INFER=ui('Рассчитать предсказание'),WAIT_INPUT=ui('Требуются входные данные'))
        lines.extend(ui('{0} · строк: {1}',actions[k],n) for k,n in sorted(data['actions'].items()))
        lines.append(ui('Отдельной редакцией подготовлены {0} дополнительных полей из {1}.',
                        data['extras']['eligible'],data['extras']['fields']))
        ch = data['check']
        if ch.get('announced'):
            lines.append(ui('Комплекты CHECK по сводной квитанции: {0}.',ch['announced']['check_fields']))
        lines.append(ui('Разделение TRAIN/CHECK: {0} · полей CHECK с паспортом: {1}',ch['split'],ch['cases']))
        if ch['cases']:
            lines.append(ui('Файлы CHECK подтверждены по {0} из {1} полей.',ch.get('verified_arrays',0),ch['cases']))
        if ch['report']:
            lines.append(ui('Проверки моделей: {0}/{1}',ch['report']['completed'],ch['report']['expected']))
        if data['archive'] and data['archive']['missing']:
            lines.append(ui('Отсутствующие файлы архива: {0}',', '.join(data['archive']['missing'])))
        lines.append(ui('Научный допуск проверяется отдельно.'))
        details.setPlainText(join_text('\n',lines))
        tabs.addTab(details,ui('Источники и состав'))
        rows = [(r['animal'] or '—',r['scene'],str(r['selectors']),r['source'],
                 ', '.join(map(str,r['window'])) or '—', r['state'],str(r['suitability']),
                 ui('Да') if r['overlap'] else ui('Нет')) for r in extra]
        tabs.addTab(filled((ui('Проект'),ui('Поле'),ui('Селекторы'),'CZI SHA',ui('Окно Z'),
                            ui('Состояние'),ui('Пригодность'),ui('Пересечение')),rows,'articleCandidates'),
                    ui('Дополнительные поля'))
        self.fields_page(tabs,units)

    def fields_page(self, tabs, units):
        from .core import TARGETS
        from .qt_text import QComboBox, QPushButton
        from PySide6.QtWidgets import QHBoxLayout, QWidget
        page = QWidget()
        layout = QVBoxLayout(page)
        tools = QHBoxLayout()
        layout.addLayout(tools)
        animal, role = QComboBox(), QComboBox()
        animal.addItem(ui('Все проекты'),'')
        for a in sorted({u['animal'] for u in units}):
            animal.addItem(a,a)
        role.addItem(ui('Полевой файл измерений'),'FIELD')
        for k,label in role_names().items():
            role.addItem(label,k)
        tools.addWidget(animal)
        tools.addWidget(role)
        tools.addStretch()
        copy = QPushButton(ui('Скопировать адрес'))
        copy.setObjectName('copyArticleFieldAddress')
        tools.addWidget(copy)
        back, more = QPushButton(ui('Назад')), QPushButton(ui('Далее'))
        tools.addWidget(back)
        tools.addWidget(more)
        note = QLabel()
        layout.addWidget(note)
        grid = table((ui('Проект'),ui('Поле'),ui('Канал'),ui('Ожидаемый SHA-256')))
        grid.verticalHeader().hide()
        grid.setObjectName('articleMissingFiles')
        layout.addWidget(grid)
        page_number = [0]
        addresses = {}
        def copy_address():
            from PySide6.QtWidgets import QApplication
            value = addresses.get(grid.currentRow())
            if value:
                QApplication.clipboard().setText(value)
        copy.clicked.connect(copy_address)
        grid.currentCellChanged.connect(lambda row,*_:copy.setEnabled(row in addresses))

        def render(reset=False):
            if reset:
                page_number[0] = 0
            r = role.currentData()
            items = []
            detail = []
            seen = set()
            for u in units:
                if animal.currentData() and u['animal'] != animal.currentData():
                    continue
                if r == 'FIELD':
                    key = u['animal'],u['scene']
                    if key in seen or u.get('field_record'):
                        continue
                    seen.add(key)
                    want = u['table_field_sha256']
                    channel = '—'
                else:
                    if u['available'].get(r):
                        continue
                    want = dict(RAW=u['source_sha'],W=u['W'],RECIPE=u['recipe'],WEIGHTS=u['model'],
                                SUPPORT=(u['support'] or {}).get('sha256'),GT=u['check'].get('GT'),
                                **{'3D':u['label']['sha256']}).get(r)
                    channel = dict(zip(TARGETS,('AF488','AF647','DAPI')))[u['target']]
                items.append((u['animal'],u['scene'],channel,want or '—'))
                detail.append(' · '.join([u['animal'],u['scene'],channel,r,'CZI '+u['source_sha'],
                                          str(u['selector']),want or '—']))
            start = page_number[0]*80
            subset = items[start:start+80]
            addresses.clear()
            addresses.update(enumerate(detail[start:start+80]))
            grid.setRowCount(len(subset))
            for i,row in enumerate(subset):
                for j,v in enumerate(row):
                    item = QTableWidgetItem(v)
                    item.setToolTip(addresses[i])
                    grid.setItem(i,j,item)
            grid.setColumnWidth(0,90)
            grid.setColumnWidth(1,205)
            if subset:
                grid.setCurrentCell(0,0)
            copy.setEnabled(bool(subset))
            back.setEnabled(start>0)
            more.setEnabled(start+len(subset)<len(items))
            note.setText(ui('Отсутствуют: {0} · показаны {1}–{2}',len(items),start+1 if items else 0,start+len(subset)))
        def turn(delta):
            page_number[0]+=delta
            render()
        animal.currentIndexChanged.connect(lambda _:render(True))
        role.currentIndexChanged.connect(lambda _:render(True))
        back.clicked.connect(lambda:turn(-1))
        more.clicked.connect(lambda:turn(1))
        render()
        tabs.addTab(page,ui('Недостающие файлы'))
