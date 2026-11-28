"""Keyboard commands for the independent acquired-YX editor only."""
from __future__ import annotations

from .ui_text import ui

import numpy as np
import weakref
from shiboken6 import isValid
from PySide6.QtCore import QEvent, QObject, Qt
from PySide6.QtWidgets import QAbstractButton, QAbstractSlider, QAbstractSpinBox, QApplication, QDialogButtonBox, QHeaderView, QVBoxLayout
from PySide6 import QtWidgets
from .qt_text import display, QDialog, QLineEdit, QTableWidget, QTableWidgetItem

TOOL_KEYS = {'a':'select', 'b':'brush', 'e':'erase', 'c':'outline', 'g':'fill',
             'h':'pan', 'p':'positive', 'o':'negative', 'x':'box', 'd':'split_component', 't':'relabel_rectangle'}
# Physical positions on the standard Russian keyboard; no OS input is injected.
RUSSIAN = {'ф':'a','и':'b','у':'e','с':'c','п':'g','р':'h','з':'p','щ':'o',
           'ч':'x','ь':'m','ш':'i','м':'v','т':'n','о':'j','л':'k','а':'f',
           'к':'r','ы':'s','я':'z','н':'y','д':'l','х':'[','ъ':']','в':'d','е':'t'}
HELP_ROWS = [
 (ui('Просмотр'),ui('Маски текущего канала: показать / скрыть'),'M',ui('Не изменяет маски или review.')),
 (ui('Просмотр'),ui('Подписи ID: показать / скрыть'),'I',ui('Переключается отдельно от масок.')),
 (ui('Просмотр'),ui('Переключить W / V'),'V',ui('Меняется только изображение для просмотра.')),
 (ui('Навигация'),ui('Предыдущий / следующий приобретённый Z'),'← / →; J / K; PageUp / PageDown',ui('Никаких новых или интерполированных Z.')),
 (ui('Навигация'),ui('Предыдущее / следующее задание'),'Alt+← / Alt+→',ui('Сохраняются существующие проверки перехода.')),
 (ui('Объекты'),ui('Выбрать объект'),ui('A, затем щелчок'),ui('Выбирает ID из маски даже при скрытом отображении.')),
 (ui('Объекты'),ui('Следующий / предыдущий ID на текущем Z'),'Tab / Shift+Tab',ui('Только при фокусе на изображении.')),
 (ui('Объекты'),ui('Новый ID'),'N',ui('Выбор нового ID сам по себе не рисует маску.')),
 (ui('Объекты'),ui('Отделить фрагмент в новый ID'),ui('D / В, затем щелчок'),ui('После применения маски щёлкните по отдельному фрагменту общего ID. Слитые клетки можно разделить контуром.')),
 (ui('Объекты'),ui('Назначить новые ID рамкой'),ui('T / Е, затем протянуть рамку'),ui('Каждый фрагмент целиком внутри рамки получит отдельный ID на текущем Z. Ctrl+Z отменяет всю правку.')),
 (ui('Правка'),ui('Кисть / ластик выбранного ID'),'B / E',ui('Радиус задан в пикселях изображения.')),
 (ui('Правка'),ui('Свободная обводка с заполнением'),'C',ui('Проведите замкнутый контур; отпускание завершает один undoable жест.')),
 (ui('Правка'),ui('Рисовать без удержания кнопки'),ui('Пробел'),ui('Начать / закончить штрих над изображением; Esc отменяет незаконченный.')),
 (ui('Правка'),ui('Заливка замкнутой области'),ui('G, затем щелчок'),ui('Действует на выбранный ID, прежний контроль конфликтов сохранён.')),
 (ui('Правка'),ui('Завершить контур по вершинам'),'Enter',ui('Сохраняет прежний инструмент контура по щелчкам.')),
 (ui('Правка'),ui('Отменить незавершённый жест / последнюю вершину'),'Esc / Backspace',ui('Принятые правки не отменяются этим действием.')),
 (ui('Правка'),ui('Уменьшить / увеличить кисть'),'[ / ]',ui('Радиус не зависит от масштаба.')),
 (ui('История'),ui('Отменить / вернуть принятую правку'),'Ctrl+Z / Ctrl+Shift+Z; Ctrl+Y',ui('Прежняя история Annotation сохраняется.')),
 (ui('Сохранение'),ui('Сохранить черновик'),'Ctrl+S',ui('Не фиксирует GT и не отмечает слой проверенным.')),
 (ui('Проверка'),ui('Поставить / снять проверку слоя, фона и ID'),'R',ui('Снятие проверки освобождает этот слой для повторной автосвязи. Автоповтор игнорируется.')),
 (ui('Маска с пересечением'),ui('Оставить для правки, затем принять или отбросить'),ui('Ластик E; кисть B; обводка C'),ui('Красным выделено пересечение. Ctrl+Z возвращает правку черновика.')),
 (ui('Масштаб'),ui('Приблизить / отдалить в точке под указателем'),ui('Колесо; = / −; кнопки + / −'),ui('Кнопки используют последнюю точку указателя над полем. Предел 10–3200%.')),
 (ui('Масштаб'),ui('Точный масштаб'),ui('Shift+колесо; Shift+= / Shift+−'),ui('Шаг 1.02, включая горизонтальный Shift-сигнал.')),
 (ui('Масштаб'),ui('Вписать / 100%'),'F / 0',ui('Один пиксель изображения при 100% соответствует логической точке окна.')),
 (ui('Масштаб'),ui('Перемещение увеличенного изображения'),ui('H; средняя кнопка; Shift+стрелки'),ui('Изменяет только положение вида.')),
 (ui('Навигация'),ui('Переключить Z колесом'),ui('Ctrl+колесо'),ui('Отдельно от масштаба, вверх — предыдущий Z.')),
 ('microSAM',ui('Положительная / отрицательная точка / рамка'),'P / O / X',ui('Предложение применяется прежней отдельной кнопкой.')),
 ('microSAM',ui('Запросить предложение'),'S',ui('Сохраняются ограничения модели и явное применение.')),
 (ui('ID через Z'),ui('Запомнить, связать или разорвать связь ID'),ui('Вкладка «ID через Z»'),ui('Прежние ручные операции; геометрия не интерполируется.')),
 (ui('ID через Z'),ui('Автоматические цепочки масок · предпросмотр'),'L',ui('Один канал, соседние исходные Z. Спорные пары не применяются; выбор оператора и одна отменяемая операция.')),
 (ui('Область'),ui('Удаление целых масок через рамку / многоугольник'),ui('Инструмент области и вкладка «Область»'),ui('Список ID проверяется перед подтверждением; только текущий Z.')),
 (ui('Правка'),ui('Разделить объект; unknown / известная поддержка'),ui('Список инструментов'),ui('Прежние явные операции на текущем приобретённом YX.')),
 ('GT',ui('Зафиксировать версию GT'),ui('Кнопка фиксации'),ui('Состав выборки, все слои/background и scientific gates проверяются отдельно.')),
 (ui('Справка'),ui('Найти функцию или клавишу'),'F1',ui('Команды также работают по физическим клавишам русской раскладки.')),
]


def show_keyboard_help(owner):
    dialog = QDialog(owner)
    dialog.setWindowTitle(ui('Аннотирование · функции и клавиши'))
    dialog.resize(930, 620)
    layout = QVBoxLayout(dialog)
    search = QLineEdit(); search.setPlaceholderText(ui('Найти функцию, раздел или клавишу…'))
    search.setClearButtonEnabled(True); layout.addWidget(search)
    table = QTableWidget(0, 4)
    table.setHorizontalHeaderLabels([ui('Раздел'),ui('Функция'),ui('Управление'),ui('Пояснение')])
    table.setEditTriggers(QTableWidget.NoEditTriggers)
    table.setWordWrap(True)
    for i, width in enumerate((100,260,220,330)): table.setColumnWidth(i,width)
    table.horizontalHeader().setSectionResizeMode(QHeaderView.Interactive)
    table.horizontalHeader().setStretchLastSection(True)
    layout.addWidget(table,1)
    def populate(text=''):
        key = text.casefold()
        rows = [r for r in HELP_ROWS if key in ' '.join(r).casefold() or key in ' '.join(display(r)).casefold()]
        table.setRowCount(len(rows))
        for i,row in enumerate(rows):
            for j,value in enumerate(row):table.setItem(i,j,QTableWidgetItem(value))
        table.resizeRowsToContents()
    search.textChanged.connect(populate);populate()
    buttons=QDialogButtonBox(QDialogButtonBox.Close);buttons.rejected.connect(dialog.reject)
    layout.addWidget(buttons);search.setFocus();dialog.exec()


class AnnotationCommands(QObject):
    """Observe Qt key dispatch without taking over text fields or other pages."""
    def __init__(self, window):
        super().__init__(window);self._window=weakref.ref(window);self._targets=[];self.attached=False
        window.destroyed.connect(self.detach)
        self.attach()

    @property
    def window(self):return self._window()

    def attach(self):
        w=self.window
        if self.attached or w is None or not isValid(w):return
        page=w.tabs.widget(5)
        # Widget-owned filters never observe unrelated dialogs or application teardown.
        targets=[w,page,*page.findChildren(QtWidgets.QWidget)]
        for widget in targets:widget.installEventFilter(self)
        self._targets=[weakref.ref(widget) for widget in targets];self.attached=True

    def detach(self,*_):
        if isValid(self):
            for reference in self._targets:
                widget=reference()
                if widget is not None and isValid(widget):widget.removeEventFilter(self)
        self._targets=[];self.attached=False

    @staticmethod
    def character(event):
        key=int(event.key())
        text=event.text().casefold()
        if not text.isprintable() or not text:
            text=chr(key).casefold() if 32<=key<=0x10ffff else ''
        return RUSSIAN.get(text,text)

    @staticmethod
    def typing_widget(widget):
        while widget is not None:
            if isinstance(widget,(QtWidgets.QLineEdit,QtWidgets.QTextEdit,QtWidgets.QPlainTextEdit,QAbstractSpinBox,QtWidgets.QComboBox)):return True
            widget=widget.parentWidget()
        return False

    def eventFilter(self, watched, event):
        w=self.window
        if not self.attached or w is None or not isValid(w):return False
        if event.type()==QEvent.WindowDeactivate and watched is w:
            w.canvas.pause_pointer()
        if event.type()!=QEvent.KeyPress or not w.isVisible() or w.tabs.currentIndex()!=5:return False
        app=QApplication.instance();focus=app.focusWidget()
        if (focus is None or not w.isAncestorOf(focus) or app.activeModalWidget() is not None
                or app.activePopupWidget() is not None or w.navigation_busy()):return False
        key=event.key();mods=event.modifiers();char=self.character(event)
        if key==Qt.Key_F1:
            if not event.isAutoRepeat():show_keyboard_help(w)
            return True
        if self.typing_widget(focus) or w.editor is None or not w.canvas.isEnabled():return False
        if isinstance(focus,QAbstractButton) and key in (Qt.Key_Space,Qt.Key_Return,Qt.Key_Enter):return False
        if isinstance(focus,QAbstractSlider) and key in (Qt.Key_Left,Qt.Key_Right,Qt.Key_Up,Qt.Key_Down,
                Qt.Key_PageUp,Qt.Key_PageDown,Qt.Key_Home,Qt.Key_End):return False
        ctrl=bool(mods & Qt.ControlModifier);alt=bool(mods & Qt.AltModifier);shift=bool(mods & Qt.ShiftModifier)
        if mods & Qt.MetaModifier:return False
        callback=None;repeat=False
        if ctrl and not alt:
            if char=='z':callback=w.redo_annotation if shift else w.undo_annotation
            elif char=='y' and not shift:callback=w.redo_annotation
            elif char=='s' and not shift:callback=w.save_annotation_draft
        elif alt and not ctrl and not shift and key in (Qt.Key_Left,Qt.Key_Right):
            button=w.task_previous if key==Qt.Key_Left else w.task_next
            callback=lambda:button.click() if button.isEnabled() else None
        elif not alt and not ctrl:
            if shift and key in (Qt.Key_Left,Qt.Key_Right,Qt.Key_Up,Qt.Key_Down):
                bar=w.canvas.horizontalScrollBar() if key in (Qt.Key_Left,Qt.Key_Right) else w.canvas.verticalScrollBar()
                delta=-40 if key in (Qt.Key_Left,Qt.Key_Up) else 40
                callback=lambda:bar.setValue(bar.value()+delta);repeat=True
            elif key in (Qt.Key_Plus,Qt.Key_Equal,Qt.Key_Minus,Qt.Key_Underscore):
                direction=-1 if key in (Qt.Key_Minus,Qt.Key_Underscore) else 1
                callback=lambda:w.canvas.zoom_by((1.02 if shift else 1.10)**direction);repeat=True
            elif key in (Qt.Key_Tab,Qt.Key_Backtab) and (focus is w.canvas or focus is w.canvas.viewport()):
                callback=lambda:self.next_object(-1 if shift or key==Qt.Key_Backtab else 1)
            elif not shift:
                if key in (Qt.Key_Left,Qt.Key_PageUp) or char=='j':callback=lambda:self.step_z(-1);repeat=True
                elif key in (Qt.Key_Right,Qt.Key_PageDown) or char=='k':callback=lambda:self.step_z(1);repeat=True
                elif char in TOOL_KEYS:callback=lambda:self.tool(TOOL_KEYS[char])
                elif char=='m':callback=w.mask_visible.toggle
                elif char=='i':callback=w.id_visible.toggle
                elif char=='v':callback=lambda:w.view_combo.setCurrentIndex(1-w.view_combo.currentIndex())
                elif char=='n':callback=w.select_new_id
                elif char=='f':callback=w.canvas.fit_image
                elif char=='r':callback=w.mark_reviewed
                elif char=='s':callback=w.ask_assistance
                elif char=='l':callback=w.open_z_links
                elif char in ('[',']'):
                    callback=lambda:w.brush_radius.setValue(w.brush_radius.value()+(-1 if char=='[' else 1));repeat=True
                elif key==Qt.Key_0:callback=w.canvas.actual_size
                elif key==Qt.Key_Space:callback=w.canvas.toggle_drawing
                elif key in (Qt.Key_Return,Qt.Key_Enter):callback=w.canvas.finish_contour
                elif key==Qt.Key_Escape:callback=w.canvas.clear_gesture
                elif key==Qt.Key_Backspace:callback=w.canvas.remove_vertex
        if callback is None:return False
        if not event.isAutoRepeat() or repeat:w.guard(callback)
        event.accept();return True

    def tool(self, value):
        w=self.window;index=w.tool_combo.findData(value)
        if index>=0:w.tool_combo.setCurrentIndex(index);w.canvas.setFocus()

    def step_z(self, amount):
        w=self.window;w.z_slider.setValue(w.z_slider.value()+amount)

    def next_object(self, direction):
        w=self.window
        if w.editor.overlap_draft is not None:
            return
        ids=[int(v) for v in np.unique(w.editor.labels[w.z_slider.value()]) if v]
        if ids:
            current=w.object_id.value();index=ids.index(current) if current in ids else (-1 if direction>0 else 0)
            w.object_id.setValue(ids[(index+direction)%len(ids)])
