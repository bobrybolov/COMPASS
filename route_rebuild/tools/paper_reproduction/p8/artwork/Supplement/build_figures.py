"""Rebuild Supplement figures from the accompanying CSV files. No raw image data are used."""
from pathlib import Path
import argparse, csv
import numpy as np
import matplotlib
matplotlib.use('Agg')
import matplotlib.pyplot as plt
from matplotlib.lines import Line2D
from matplotlib.backends.backend_pdf import PdfPages
from matplotlib.colors import LinearSegmentedColormap, TwoSlopeNorm
from matplotlib.ticker import MaxNLocator, FuncFormatter
from PIL import Image,ImageOps

HERE=Path(__file__).resolve().parent
M=['TH','NeuN','DAPI']; W=[1,4,6,8]
ID={'488_soma':'TH','647_soma':'NeuN','DAPI_nucleus':'DAPI'}
C=['#32646a','#96654a']; LIGHT='#ccd1d0'; DARK='#202a2d'; MARK=['o','s','^','D']
plt.rcParams.update({'font.size':8.3,'font.family':'DejaVu Sans','axes.labelcolor':DARK,'text.color':DARK,'axes.edgecolor':'#849295','axes.linewidth':.6,'xtick.color':DARK,'ytick.color':DARK,'axes.spines.right':False,'axes.spines.top':False,'pdf.fonttype':42,'svg.fonttype':'none'})
def load(folder,name):
    with (folder/(name+'.csv')).open(encoding='utf-8-sig',newline='') as f:return list(csv.DictReader(f))
def dec(x,n=1):return ('%.*f'%(n,x)).replace('.',',').replace('-','−')
def fmt(ax):
    ax.yaxis.set_major_formatter(FuncFormatter(lambda x,pos:('%g'%x).replace('.',',').replace('-','−')))
    ax.tick_params(length=2.8,width=.6,pad=2)
def pen(ax,xs,ys,labels=W):
    for i,(l,r) in enumerate(zip(xs,ys)):
        xpos=i+1; ax.plot([xpos-.15,xpos+.15],[l,r],c='#9aa8a6',lw=.8,zorder=1)
        for pos,val,col in [(xpos-.15,l,C[0]),(xpos+.15,r,C[1])]:
            ax.plot(pos,val,ls='none',marker=MARK[i%4],mfc='white' if col==C[0] else col,mec=col,mew=.85,ms=4.2,zorder=3)
    ax.set_xticks(np.arange(len(xs))+1,labels);ax.set_xlim(.55,len(xs)+.45);ax.grid(axis='y',c='#dae0e0',lw=.5);fmt(ax)
def key(fig,y):
    h=[Line2D([],[],marker='o',ms=4.5,mfc='white',mec=C[0],ls='none',label='LOCAL'),Line2D([],[],marker='o',ms=4.5,mfc=C[1],mec=C[1],ls='none',label='FIXED100')]
    fig.legend(handles=h,loc='center right',bbox_to_anchor=(.975,y),ncol=2,frameon=False,handlelength=1,handletextpad=.22,columnspacing=1.2,fontsize=8)
def ptitle(f,y,t): f.text(.025,y,t,fontsize=10,weight='bold',va='center')
def heat(data,out):
    curves=load(data,'S17B_curve'); fields=load(data,'S17B_fields')
    fig=plt.figure(figsize=(6.55,5.75)); ptitle(fig,.967,'a   Внутренняя проверка на отложенных обучающих участках')
    grids=fig.add_gridspec(1,3,left=.075,right=.965,bottom=.62,top=.89,wspace=.27)
    for i,m in enumerate(M):
        a=fig.add_subplot(grids[i]);rows=[r for r in curves if ID[r['target']]==m]
        ep=[int(r['epoch']) for r in rows]
        for k,col,lin in [('AP50',C[0],'-'),('AP75',C[1],'--')]:a.plot(ep,[float(r[k]) for r in rows],marker='o',markersize=2,ls=lin,color=col,lw=1.2)
        a.set(ylim=(0,.85),xticks=[0,30,60,90],xlabel='Эпоха');a.set_title(m,fontsize=9);fmt(a);a.grid(axis='y',c=LIGHT,lw=.4)
        if i==0:a.set_ylabel('XY AP')
    fig.text(.75,.926,'AP50  ━',color=C[0],ha='right');fig.text(.79,.926,'AP75  – –',color=C[1]);ptitle(fig,.515,'b   Минимальная разность с BASE в худшей для участка точке')
    rows=sorted([r for r in fields if r['marker']=='TH'], key=lambda x:(int(x['week']),int(x['field'][1:])))
    labs=[f'M{W.index(int(r["week"]))+1} {r["field"]}' for r in rows]
    arr=np.array([[float(next(x for x in fields if x['marker']==m and x['field_key']==r['field_key'])[k+'_min_delta']) for r in rows] for m in M for k in ['AP50','AP75']])
    ax=fig.add_axes((.16,.135,.815,.30));cm=LinearSegmentedColormap.from_list('diff',['#99634f','#f8f8f6','#376e74'])
    lim=max(.17,np.abs(arr).max());ax.imshow(arr,aspect='auto',cmap=cm,norm=TwoSlopeNorm(0,-lim,lim))
    for j in range(arr.shape[0]):
        for i in range(arr.shape[1]):ax.text(i,j,dec(arr[j,i],2),ha='center',va='center',fontsize=7.5,color=('white' if abs(arr[j,i])>lim*.64 else DARK),weight=('bold' if arr[j,i]<-.02 else 'normal'))
    ax.set_yticks(range(6),[m+' '+k for m in M for k in ('AP50','AP75')]);ax.set_xticks(range(8),labs,rotation=35,ha='right',fontsize=7.5);ax.tick_params(length=0)
    fig.text(.025,.037,'Жирным выделено снижение более чем на 0,02. На каждом участке проверены эпохи 10–90.',fontsize=7.4)
    return fig
def check(data):
    rows=load(data,'S17D_by_mouse');fig=plt.figure(figsize=(6.55,7.15));ptitle(fig,.974,'c   Точность сегментации на 16 проверочных участках');key(fig,.936)
    def get(m,k,v):return [float(next(r for r in rows if r['variant']==v and r['marker']==m and int(r['week'])==w)[k]) for w in W]
    outer=fig.add_gridspec(3,3,left=.12,right=.965,bottom=.49,top=.88,wspace=.22,hspace=.24)
    for j,m in enumerate(M):
        for i,(k,title) in enumerate([('AP75','3D AP75'),('recall50','Полнота'),('precision50','Доля верных')]):
            ax=fig.add_subplot(outer[j,i]);pen(ax,get(m,k,'LOCAL'),get(m,k,'FIXED100'),['M1','M2*' if m=='NeuN' else 'M2','M3','M4']);ax.set_ylim(0,1);ax.set_yticks([0,.5,1])
            if j<2:ax.tick_params(labelbottom=False)
            if j==0:ax.set_title(title,fontsize=8.5)
            if i==0:ax.set_ylabel(m,weight='bold')
    ptitle(fig,.42,'d   Отклонение числа обнаружений от ручного подсчёта')
    grids=fig.add_gridspec(2,3,left=.12,right=.965,top=.352,bottom=.081,wspace=.22,hspace=.36)
    for j,dom in enumerate(['FULL_9Z','P10']):
        for i,m in enumerate(M):
            a=fig.add_subplot(grids[j,i]);pen(a,get(m,'signed_error_'+dom,'LOCAL'),get(m,'signed_error_'+dom,'FIXED100'),['M1','M2*' if m=='NeuN' else 'M2','M3','M4']);a.axhline(0,c='#6c7376',lw=.65,ls='--');a.set_ylim((-80,65) if j==0 else (-32,22));a.yaxis.set_major_locator(MaxNLocator(3))
            if j==0:a.set_title(m,fontsize=8.5);a.tick_params(labelbottom=False)
            if i==0:a.set_ylabel('Окно, N' if j==0 else 'P10, N')
    fig.text(.025,.015,'* Для NeuN у M2 локальные веса получены за фиксированные 100 эпох.',fontsize=7.4)
    return fig
def getvals(rows,keys,k,branch):
    rr=[r for r in rows if all(r[a]==v for a,v in keys.items()) and r['branch']==branch]
    assert len(rr)==4,(keys,k,branch,len(rr));return [float(next(r for r in rr if int(r['week'])==w)[k]) for w in W]
def morphology(data):
    morph=load(data,'S18A_morphology');match=load(data,'S18A_matched');masks=load(data,'S18B_masks')
    fig=plt.figure(figsize=(6.55,7.35));ptitle(fig,.974,'a   Объём объекта в защищённой рамке P10');key(fig,.935)
    grid=fig.add_gridspec(2,3,left=.12,right=.975,bottom=.497,top=.87,wspace=.28,hspace=.37)
    for i,m in enumerate(M):
        for j in range(2):
            a=fig.add_subplot(grid[j,i]);keys=dict(cohort='P10',feature='volume_um3',marker=m);tb=morph if j==0 else match;k='median' if j==0 else 'median_absolute_relative_error_pct'
            if j==0:
                gt=getvals(tb,keys,k,'GT');a.plot(range(1,5),gt,marker='_',ls='none',c='#1b1b1b',ms=11,mew=1.25,zorder=5)
            l=getvals(tb,keys,k,'LOCAL');r=getvals(tb,keys,k,'COMMON');pen(a,l,r,['M1','M2','M3','M4']);a.set_ylim(bottom=0);a.yaxis.set_major_locator(MaxNLocator(3))
            if i==0:a.set_ylabel('Медиана, мкм³' if j==0 else 'Ошибка пары, %',fontsize=8)
            if j==0:a.set_title(m,fontsize=9)
    fig.text(.10,.461,'Чёрная черта — медиана разметки. Ошибка пары рассчитана на общих GT-объектах.',fontsize=7.4)
    ptitle(fig,.407,'b   Ошибка объёма объединения масок');grid=fig.add_gridspec(2,3,left=.12,right=.975,bottom=.066,top=.343,wspace=.26,hspace=.40)
    for j,dom in enumerate(['FULL_9Z','P10']):
        for i,m in enumerate(M):
            a=fig.add_subplot(grid[j,i]);keys=dict(domain=dom,marker=m);l=np.abs(getvals(masks,keys,'mask_relative_error_pct','LOCAL'));r=np.abs(getvals(masks,keys,'mask_relative_error_pct','COMMON'));pen(a,l,r,['M1','M2','M3','M4']);a.set_ylim(0, max(65,l.max()+5,r.max()+5));a.yaxis.set_major_locator(MaxNLocator(3))
            if i==0:a.set_ylabel('Окно, %' if j==0 else 'P10, %',fontsize=8)
            if j==0:a.set_title(m,fontsize=8.5)
    return fig
def relations(data):
    links=load(data,'S18C_links');scores=load(data,'S18C_F1');density=load(data,'S18D_density')
    fig=plt.figure(figsize=(6.55,6.6));ptitle(fig,.972,'c   Отклонение доли от GT и совпадение конкретных связей в P10');key(fig,.929)
    grid=fig.add_gridspec(2,5,left=.103,right=.977,top=.839,bottom=.51,wspace=.32,hspace=.42)
    dirs=[('TH→NeuN','TH→NeuN'),('NeuN→TH','NeuN→TH'),('DAPI→TH','DAPI→TH'),('DAPI→NeuN','DAPI→NeuN'),('DAPI→сомы','DAPI без обоих')]
    for j in range(2):
        for i,(d,title) in enumerate(dirs):
            a=fig.add_subplot(grid[j,i]);keys=dict(domain='P10',direction=d,category='zero_both' if i==4 else 'qualified');tb=links if j==0 else scores;k='error_pp' if j==0 else 'F1'
            l=np.array(getvals(tb,keys,k,'LOCAL'));r=np.array(getvals(tb,keys,k,'COMMON'))
            if j==0:l=np.abs(l);r=np.abs(r)
            pen(a,l,r,['1','2','3','4']);a.set_ylim(0,max(56,l.max()+2,r.max()+2) if j==0 else 1);a.yaxis.set_major_locator(MaxNLocator(3))
            if i==0:a.set_ylabel('|Δ доли|, п.п.' if j==0 else 'F1 связи')
            if j==0:a.set_title(title,fontsize=7.1)
            if j==1:a.set_xlabel('Мышь',fontsize=7)
    ptitle(fig,.416,'d   Ошибка плотности на объём масок другого канала')
    grid=fig.add_gridspec(1,4,left=.105,right=.977,top=.328,bottom=.095,wspace=.34)
    for i,(d,p,label) in enumerate([('FULL_9Z','TH|NeuN','TH / NeuN'),('P10','TH|NeuN','TH / NeuN'),('FULL_9Z','NeuN|DAPI','NeuN / DAPI'),('P10','NeuN|DAPI','NeuN / DAPI')]):
        a=fig.add_subplot(grid[i]);k=dict(domain=d,pair=p);l=np.abs(getvals(density,k,'density_relative_error_pct','LOCAL'));r=np.abs(getvals(density,k,'density_relative_error_pct','COMMON'));pen(a,l,r,['M1','M2','M3','M4']);a.set_ylim(0,max(55,l.max()+3,r.max()+3));a.set_title(label+'\n'+('Окно' if d=='FULL_9Z' else 'P10'),fontsize=8.2);a.yaxis.set_major_locator(MaxNLocator(4))
        if i==0:a.set_ylabel('|Ошибка|, %')
    fig.text(.04,.031,'TH / NeuN и NeuN / DAPI — число якорей на объём объединения масок второго канала.',fontsize=7.4)
    return fig
def recall(data):
    rr=load(data,'S4f_TH');fig=plt.figure(figsize=(6.45,2.1));ptitle(fig,.91,'f   Полнота обнаружения размеченных TH⁺-тел')
    a=fig.add_axes((.1,.24,.68,.53));yy=np.arange(4)[::-1]
    for j,r in enumerate(rr):
        n=int(r['n_gt']);l=100*int(r['base_tp'])/n;q=100*int(r['local_tp'])/n
        a.plot([l,q],[yy[j]]*2,color='#8c9a9c');a.plot(l,yy[j],marker='o',markerfacecolor='white',markeredgecolor=C[0],ms=5);a.plot(q,yy[j],marker='o',color=C[0],ms=5)
        fig.text(.81,.24+.53*(yy[j]+.45)/3.9,'+'+dec(q-l)+' п.п.',fontsize=8)
    a.set(xlim=(0,80),ylim=(-.45,3.45),yticks=yy,yticklabels=['M1','M2','M3','M4'],xlabel='Размеченные TH⁺-тела с совпадением, %');a.grid(axis='x',c=LIGHT,lw=.4);a.tick_params(labelsize=8)
    fig.text(.10,.012,'Открытые точки — BASE, заполненные — LOCAL. Исторический G0, IoU ≥ 0,50.',fontsize=7.2)
    return fig
def save(out,name,figs):
    with PdfPages(out/(name+'.pdf')) as pdf:
        for i,f in enumerate(figs,1):
            pdf.savefig(f);f.savefig(out/(name+(('_'+str(i)) if len(figs)>1 else '')+'.png'),dpi=320,facecolor='white');plt.close(f)
    if len(figs)>1:
        thumbs=[]
        for i in range(1,len(figs)+1):
            im=Image.open(out/f'{name}_{i}.png').convert('RGB');im.thumbnail((1050,1300));thumbs.append(im)
        im=Image.new('RGB',(sum(x.width for x in thumbs),max(x.height for x in thumbs)),'white');x=0
        for t in thumbs:im.paste(t,(x,0));x+=t.width
        im.save(out/f'{name}.png')
def main():
    arg=argparse.ArgumentParser();arg.add_argument('--data',type=Path,default=HERE/'tables');arg.add_argument('--out',type=Path,default=HERE/'figures')
    a=arg.parse_args();a.out.mkdir(parents=True,exist_ok=True)
    save(a.out,'S4f',[recall(a.data)]);save(a.out,'S19',[heat(a.data,a.out),check(a.data)]);save(a.out,'S20',[morphology(a.data),relations(a.data)])
if __name__=='__main__':main()
