"""Small quantitative panels for CHECK comparisons. Missing observations leave gaps."""
from PySide6.QtCore import QPointF, QRectF, Qt
from PySide6.QtGui import QColor, QPainter, QPen

from .article_domain_ui import number
from .qt_text import QWidget, display
from .ui_text import ui


class Curves(QWidget):
    colors=('#087d75','#ac5429','#5651a5','#1975af')
    def __init__(self):
        super().__init__()
        self.setMinimumHeight(125)
        self.series=[]
        self.labels=[]
        self.caption=''
        self.heat=self.diagonal=self.signed=self.paired=False

    def show_series(self,labels,series,caption='',*,heat=False,diagonal=False,signed=False,paired=False):
        self.labels,self.series,self.caption,self.heat=labels,series,caption,heat
        self.diagonal,self.signed,self.paired=diagonal,signed,paired
        self.update()

    def paintEvent(self,event):
        p=QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        ink=self.palette().text().color()
        p.setPen(ink)
        values=[v for _,row in self.series for v in row if v is not None]
        if not values:
            p.drawText(self.rect(),Qt.AlignCenter,display(ui('Нет измерений на выбранной опоре')))
            p.end()
            return
        l,r,top,bottom=83,self.width()-24,30,self.height()-23
        lo,hi=min(values),max(values)
        if hi==lo:
            span=max(abs(hi)*.04,.005)
            lo,hi=lo-span,hi+span
        p.drawText(7,17,display(self.caption))
        font=p.font();font.setPointSizeF(max(8,font.pointSizeF()-1));p.setFont(font)
        n=len(self.labels)
        def x(i):
            return l+(i+.5)*(r-l)/max(1,n)
        if self.heat:
            h=(bottom-top)/len(self.series)
            for j,(name,arr) in enumerate(self.series):
                p.setPen(ink);p.drawText(3,round(top+(j+.7)*h),display(name))
                for i,v in enumerate(arr):
                    pos=QRectF(l+i*(r-l)/n,top+j*h,(r-l)/n-1,h-1)
                    if v is not None:
                        if self.signed:
                            strength=abs(v)/max(abs(lo),abs(hi),1e-30)
                            color=QColor.fromHsvF(.585 if v<0 else .065,.06+.72*strength,.97)
                        else:
                            color=QColor.fromHsvF(.48,.14+.70*(v-lo)/(hi-lo),.92)
                        p.fillRect(pos,color)
                        p.setPen(QColor('#132b2b'))
                        if pos.width()>42:
                            p.drawText(pos,Qt.AlignCenter,format(v,'.3g'))
                    if self.diagonal and i==j:
                        p.setBrush(Qt.NoBrush);p.setPen(QPen(QColor('#285457'),2));p.drawRect(pos.adjusted(1,1,-1,-1))
        else:
            for j in range(3):
                frac=j/2;y=round(bottom-frac*(bottom-top))
                p.setPen(QColor('#a4aaad'));p.drawLine(l,y,r,y)
                p.setPen(ink);p.drawText(2,y+3,number(lo+(hi-lo)*frac))
            if self.paired and len(self.series)==2:
                p.setPen(QPen(QColor('#959b9e'),1))
                for i,(a,b) in enumerate(zip(self.series[0][1],self.series[1][1])):
                    if a is not None and b is not None:
                        p.drawLine(QPointF(x(i)-4,bottom-(a-lo)*(bottom-top)/(hi-lo)),
                                   QPointF(x(i)+4,bottom-(b-lo)*(bottom-top)/(hi-lo)))
            offset=r
            for j,(name,arr) in reversed(list(enumerate(self.series))):
                color=QColor(self.colors[j%len(self.colors)])
                offset-=p.fontMetrics().horizontalAdvance(display(name))+20
                p.setPen(color);p.drawText(offset,17,display(name))
                prev=None
                for i,v in enumerate(arr):
                    if v is None:
                        prev=None;continue
                    point=QPointF(x(i)+(8*j-4 if self.paired else 0),bottom-(v-lo)*(bottom-top)/(hi-lo))
                    p.setPen(QPen(color,2));p.setBrush(color)
                    if prev is not None and not self.paired:p.drawLine(prev,point)
                    p.drawEllipse(point,2.6,2.6);prev=point
        p.setPen(ink)
        stride=max(1,(n+10)//11)
        for i,label in enumerate(self.labels):
            if i%stride==0 or i==n-1:
                p.drawText(QRectF(x(i)-44,bottom+2,88,20),Qt.AlignHCenter|Qt.AlignTop,str(label))
        p.end()
