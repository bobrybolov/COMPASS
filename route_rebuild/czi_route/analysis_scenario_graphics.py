"""Accessible vector figures used unchanged by the HTML and PDF renderer."""
from html import escape

from .analysis_dataset_math import number
from .analysis_scenario_panels import formatted

WIDTH=1000
HEIGHT=408
INK='#173249'
MUTED='#526a7e'
COLORS=('#17786f','#3464a3','#b46330','#74438d','#237966','#606e80')


def short(s,n=41):
    s=str(s)
    return s if len(s)<=n else s[:n-1]+'…'


def _tick(value):
    return format(value,'.4g').replace('.',',')


def _text(x,y,value,*,size=15,color=INK,align='start',weight='normal'):
    return (f'<text x="{x:.2f}" y="{y:.2f}" fill="{color}" font-size="{size}" '
            f'text-anchor="{align}" font-weight="{weight}">{escape(str(value))}</text>')


def _line(x,y,X,Y,color='#b4c4d1',width=1,dash=''):
    return (f'<line x1="{x:.2f}" y1="{y:.2f}" x2="{X:.2f}" y2="{Y:.2f}" stroke="{color}" '
            f'stroke-width="{width}"'+(f' stroke-dasharray="{dash}"' if dash else '')+'/>')


def _dot(x,y,color,r=4,outline=None):
    return f'<circle cx="{x:.2f}" cy="{y:.2f}" r="{r}" fill="{color}" stroke="{outline or color}"/>'


def _svg(title,items):
    return (f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {WIDTH} {HEIGHT}" width="{WIDTH}" height="{HEIGHT}" '
            f'role="img" aria-label="{escape(title,quote=True)}" font-family="DejaVu Sans, sans-serif">'
            f'<rect width="{WIDTH}" height="{HEIGHT}" rx="10" fill="#f3f7fa"/>'+''.join(items)+'</svg>')


def _chart(panel):
    points=[p for p in panel['points'] if p.get('x') is not None and number(p['value'])]
    if not points:return []
    kind=panel['kind'];box=kind=='box';category=kind in ('category','box')
    names=list(dict.fromkeys(p.get('series') or '' for p in points))
    keys=list(dict.fromkeys(p['x'] for p in points))
    numeric=all(number(k) for k in keys)
    if numeric:keys.sort()
    xpos={k:float(k) if numeric and not category else i for i,k in enumerate(keys)}
    if category:xlo,xhi=-.5,len(keys)-.5
    else:xlo,xhi=min(xpos.values()),max(xpos.values())
    yvals=[v for p in points for v in (p['quantiles'] if box else (p['value'],))]
    ylo,yhi=min(yvals),max(yvals)
    if kind=='equality' and numeric:
        xlo=ylo=min(xlo,ylo);xhi=yhi=max(xhi,yhi)
    if category and not box:ylo,yhi=min(ylo,0),max(yhi,0)
    if xlo==xhi:xlo-=.5;xhi+=.5
    if ylo==yhi:
        pad=abs(ylo)*.05 or .5
        ylo-=pad;yhi+=pad
    left,right,top=110,953,37
    bottom=298 if len(names)>3 else 324
    px=lambda x:left+(right-left)*(x-xlo)/(xhi-xlo)
    py=lambda y:bottom-(bottom-top)*(y-ylo)/(yhi-ylo)
    out=[]
    for i in range(6):
        y=ylo+(yhi-ylo)*i/5
        out.extend((_line(left,py(y),right,py(y)),_text(left-8,py(y)+4,_tick(y),size=12,align='end')))
    if numeric and not category:
        for i in range(6):
            x=xlo+(xhi-xlo)*i/5
            out.extend((_line(px(x),top,px(x),bottom),
                        _text(px(x),bottom+18,_tick(x),size=12,align='middle')))
    else:
        count=min(7,len(keys))
        indices=[round(i*(len(keys)-1)/max(count-1,1)) for i in range(count)]
        for i in indices:
            k=keys[i]
            out.append(_text(px(xpos[k]),bottom+18,short(k,22 if count<=5 else 17),size=12,align='middle'))
    out.extend((_line(left,top,left,bottom,INK),_line(left,bottom,right,bottom,INK),
                _text(left,21,panel['unit'],size=13,weight='bold'),
                _text((left+right)/2,bottom+40,panel.get('x_unit') or 'Категория',size=13,align='middle')))
    if kind=='equality' and numeric:out.append(_line(px(xlo),py(ylo),px(xhi),py(yhi),INK,1.3,'6 5'))
    if category:
        step=(right-left)/len(keys);group_width=min(170,step*.73);shift=group_width/max(len(names),1)
    for i,name in enumerate(names):
        group=[p for p in points if (p.get('series') or '')==name]
        col=COLORS[i%len(COLORS)]
        dash='5 3' if ('40 мкм' in name or i>=len(COLORS)) else ''
        if kind=='line':
            pp=[(px(xpos[p['x']]),py(p['value'])) for p in sorted(group,key=lambda p:xpos[p['x']])]
            if panel.get('step'):
                pp=[pp[0]]+[coord for j,(x,y) in enumerate(pp[1:]) for coord in ((x,pp[j][1]),(x,y))]
            if len(pp)>1:
                coords=' '.join(f'{x:.2f},{y:.2f}' for x,y in pp)
                out.append(f'<polyline points="{coords}" fill="none" stroke="{col}" stroke-width="2" stroke-dasharray="{dash}"/>')
            if len(pp)>24:continue
        for p in group:
            x,y=px(xpos[p['x']]),py(p['value'])
            if category:x+=(i-(len(names)-1)/2)*shift
            if box:
                lo,q1,median,q3,hi=(py(v) for v in p['quantiles'])
                w=min(16,shift*.64)
                out.extend((_line(x,hi,x,lo,col,1.4),_line(x-w/2,hi,x+w/2,hi,col,1.4),
                            _line(x-w/2,lo,x+w/2,lo,col,1.4),
                            f'<rect x="{x-w/2:.2f}" y="{q3:.2f}" width="{w:.2f}" height="{max(.7,q1-q3):.2f}" fill="#f3f7fa" stroke="{col}"/>',
                            _line(x-w/2,median,x+w/2,median,col,2)))
            elif category:
                # Grouped dots keep small or exactly zero values visible.
                if '40 мкм' in name or '40 мкм' in str(p['x']):
                    out.append(_dot(x,y,'#f3f7fa',4,col))
                else:
                    out.append(_dot(x,y,col,4))
            elif i%2:
                out.append(f'<rect x="{x-2.2:.2f}" y="{y-2.2:.2f}" width="4.4" height="4.4" fill="{col}"/>')
            else:out.append(_dot(x,y,col,2.5))
    if len(names)>1:
        for i,name in enumerate(names[:9]):
            x=44+i%3*316;y=bottom+57+i//3*15
            out.extend((_line(x,y-4,x+15,y-4,COLORS[i%len(COLORS)],2),
                        _text(x+20,y,short(name,40),size=11,color=INK)))
    elif names[0]:
        out.append(_text(left,bottom+57,short(names[0],100),size=12,color=COLORS[0]))
    if len(names)>9:out.append(_text(956,402,'Все серии — в точных строках',size=11,align='end',color=MUTED))
    return out


def _ledger(panel):
    rows=panel['entries']
    out=[_text(35,33,'Измерение / конфигурация',weight='bold'),
         _text(577,33,'Статус и основание',weight='bold')]
    for i,row in enumerate(rows):
        y=64+i*27
        out.extend((_line(34,y+9,967,y+9),_text(35,y,short(row['label'],67),size=13),
                    _text(577,y,short(row['detail'],52),size=13,color=MUTED)))
    return out


def _map(panel):
    pts=[p for p in panel['points'] if number(p['value'])]
    if not pts:return []
    xs=sorted({p['x'] for p in pts});ys=sorted({p['y'] for p in pts})
    dx=790/len(xs);dy=285/len(ys);x0=113;y0=331
    px=lambda x:x0+(x-xs[0])/(xs[-1]-xs[0])*(790-dx)+dx/2 if len(xs)>1 else x0+dx/2
    py=lambda y:y0-((y-ys[0])/(ys[-1]-ys[0])*(285-dy)+dy/2) if len(ys)>1 else y0-dy/2
    vmax=max(abs(p['value']) for p in pts) or 1
    out=[]
    for p in pts:
        col='#207969' if p['value']>=0 else '#b95c26'
        v=abs(p['value'])/vmax
        out.append(f'<rect x="{px(p["x"])-dx/2:.2f}" y="{py(p["y"])-dy/2:.2f}" '
                   f'width="{dx:.2f}" height="{dy:.2f}" fill="{col}" fill-opacity="{.11+.82*v:.3f}"/>')
    for seq,project in ((xs,px),(ys,py)):
        for i in range(0,len(seq),max(1,(len(seq)+3)//5)):
            x,y=(project(seq[i]),y0+20) if seq is xs else (x0-7,project(seq[i])+4)
            out.append(_text(x,y,formatted(seq[i]),size=12,align='middle' if seq is xs else 'end'))
    for field,col in (('baseline',INK),('declared','#ffffff')):
        p=panel.get(field)
        if p and xs[0]<=p[0]<=xs[-1] and ys[0]<=p[1]<=ys[-1]:out.append(_dot(px(p[0]),py(p[1]),col,6,INK))
    a,b=panel['N_A'],panel['N_B']
    def root(x):
        if panel['x_unit']=='k A':return a*x/b if b else None
        return a+x-b
    hit=[]
    for x in xs:
        y=root(x)
        if y is not None and ys[0]<=y<=ys[-1]:hit.append((px(x),py(y)))
    if len(hit)>1:out.append(_line(*hit[0],*hit[-1],INK,2,'6 4'))
    out += [_text(113,26,panel['y_unit']),_text(510,377,panel['x_unit'],align='middle'),
            _text(111,400,'Штриховая линия · равенство     Тёмная точка · исходный счёт     Светлая · объявленная гипотеза',size=13)]
    return out


def render(panel):
    if panel['kind']=='ledger':
        items=_ledger(panel)
    elif panel['kind']=='map':
        items=_map(panel)
    else:
        items=_chart(panel)
    return _svg(panel['title'],items)
