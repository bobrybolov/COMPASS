"""View committed TRAIN history, never perform policy selection in the GUI."""
from PySide6.QtCore import Qt,QPointF
from PySide6.QtGui import QPainter,QColor,QPen
from .qt_text import QWidget,display
from .ui_text import ui
from .ui_language import application_language


class TrainingPlot(QWidget):
    def __init__(self,parent=None):
        super().__init__(parent)
        self.curve=None
        self.setMinimumHeight(200)
        application_language().language_changed.connect(self.update)

    def set_curve(self,curve):
        if curve!=self.curve:
            self.curve=curve;self.update()

    def paintEvent(self,event):
        p=QPainter(self);p.fillRect(self.rect(),QColor('#f4f7f9'))
        c=self.curve or {};rows=c.get('events',[])
        p.setPen(QColor('#29445a'))
        p.drawText(14,22,display(ui('Внутренняя оценка TRAIN · AP50 / AP75 · CHECK не используется')))
        if not rows:
            p.drawText(14,50,display(ui('Сохранённых точек поиска пока нет; фиксированное обучение не имеет поиска.')))
            p.end();return
        w=max(1,self.width()-100);h=max(1,self.height()-80);left=48;top=38
        p.drawLine(left,top,left,top+h);p.drawLine(left,top+h,left+w,top+h)
        for n in (0,.5,1):
            y=top+h*(1-n);p.drawText(8,int(y)+4,str(n))
        for n in (0,50,100):p.drawText(int(left+w*n/100)-4,top+h+20,str(n))
        p.drawText(left,top+h+36,display(ui('Эпохи внутреннего поиска')))
        def point(epoch,value):return QPointF(left+w*epoch/100,top+h*(1-value))
        for base,color in [(c.get('baseline'),'#087e83'),(c.get('baseline_AP75'),'#5574c5')]:
            if base is not None:
                p.setPen(QPen(QColor(color),1,Qt.DashLine));p.drawLine(point(0,base),point(100,base))
        for metric,color in [('AP50','#087e83'),('AP75','#5574c5')]:
            prior=None
            for row in rows:
                value=row.get(metric)
                if value is None:prior=None;continue
                current=point(row['epoch'],value);p.setPen(QPen(QColor(color),2))
                if prior is not None:p.drawLine(prior,current)
                p.setBrush(QColor(color if row.get('admissible') is not False else '#cf731a'))
                p.drawEllipse(current,4,4);prior=current
        p.setPen(QPen(QColor('#087e83'),2));p.drawLine(left+8,top+12,left+23,top+12);p.drawText(left+28,top+16,'AP50')
        p.setPen(QPen(QColor('#5574c5'),2));p.drawLine(left+75,top+12,left+90,top+12);p.drawText(left+95,top+16,'AP75')
        p.setPen(QColor('#29445a'))
        p.drawText(left+150,top+16,display(ui('Пунктир — исходные веса; оранжевый — не пройдены ограничения')))
        p.end()


class DosePlot(QWidget):
    """Comparable display coordinates, not a model selection rule.

    Histories can use different definitions of an epoch. The y coordinate is
    the observed update count, not a derived value from epoch times n.
    """
    def __init__(self,parent=None):
        super().__init__(parent)
        self.rows=[];self.selected=None
        self.setMinimumHeight(145)
        application_language().language_changed.connect(self.update)

    def set_rows(self,rows,selected):
        self.rows=rows;self.selected=selected;self.update()

    def paintEvent(self,event):
        p=QPainter(self);p.fillRect(self.rect(),QColor('#f4f7f9'));p.setPen(QColor('#29445a'))
        p.drawText(10,18,display(ui('Фактическая доза · видимая страница · эпохи не унифицированы')))
        numeric=[r for r in self.rows if type(r.get('updates')) in (int,float) and type(r.get('epochs')) in (int,float)]
        if not numeric:
            p.drawText(10,44,display(ui('Нет подтверждённых чисел дозы для отображения.')));p.end();return
        xmax=max(1,max(r['epochs'] for r in numeric));ymax=max(1,max(r['updates'] for r in numeric))
        left=78;top=29;w=max(20,self.width()-left-18);h=max(20,self.height()-top-27)
        p.drawLine(left,top,left,top+h);p.drawLine(left,top+h,left+w,top+h)
        p.drawText(4,top+8,f'{ymax:g}');p.drawText(left,top+h+18,'0');p.drawText(left+w-40,top+h+18,f'{xmax:g}')
        p.drawText(4,top+h//2,display(ui('Обновления')));p.drawText(left+w//2,top+h+18,display(ui('Эпохи')))
        for r in numeric:
            x=left+w*r['epochs']/xmax;y=top+h*(1-r['updates']/ymax)
            mode=r.get('mode') or ''
            color='#8655b4' if 'MATCHED_DOSE' in mode else '#cf731a' if r.get('route')=='ORTHOGONAL' else '#087e83' if r.get('selected_parent') else '#5574c5'
            p.setPen(QPen(QColor('#182d44' if r is self.selected else color),2))
            p.setBrush(QColor(color));p.drawEllipse(QPointF(x,y),6 if r is self.selected else 3.5,6 if r is self.selected else 3.5)
        p.end()
