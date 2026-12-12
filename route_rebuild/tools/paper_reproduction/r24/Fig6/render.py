"""Reproduce Fig6. Panels a–d compare field sets under UNION_4. Panel e compares ALL_IDS and UNION_4 within the same 714 fields."""
from pathlib import Path
import csv
import matplotlib
matplotlib.use('Agg')
import matplotlib.pyplot as plt
from matplotlib.ticker import FuncFormatter
from matplotlib.lines import Line2D

root=Path(__file__).resolve().parent
def read(folder, pattern):
    path,=(root/'data'/folder).glob(pattern)
    with path.open(encoding='utf-8-sig',newline='') as f: return list(csv.DictReader(f))
def select(rows, **keys):
    row,=[r for r in rows if all(r.get(k)==str(v) for k,v in keys.items())]
    return row
def write(name,rows):
    with (root/'data'/name).open('w',encoding='utf-8-sig',newline='') as out:
        w=csv.DictWriter(out,fieldnames=list(rows[0]));w.writeheader();w.writerows(rows)

s16=[read('s16','fig7_'+letter+'*csv') for letter in 'ABCD']
den=read('source','density*'); neu=read('source','cluster*'); dapi=read('source','DAPI*')
photo=read('source','four_th*'); nn=read('source','nearest*'); scenes=read('source','summary*')
profile_counts=read('s16','profile_counts_S16B.csv')
weeks=[1,4,6,8]
names=['NeuN_profile_coverage','DAPI_larger_nucleus_brighter','TH_matched_NeuN_brighter','NN_NeuN_to_other_NeuN','NN_TH_to_other_NeuN']
records=[]; changes=[]
for j,week in enumerate(weeks):
    fixed=dict(week=week,channel='TH',domain='GEOMETRIC',zone='whole',min_z=3,donor='',donor_qc='ALL_IDS')
    accepted=select(den,**fixed,qc='UNION_4'); allids=select(den,**fixed,qc='ALL_IDS')
    scene=select(scenes,week=week); animal=scene['animal']
    nf0,nf1=int(scene['fields']),int(scene['retained'])
    def count(row,n):return int(float(row['N_'+str(n)]))
    n0,n1=count(accepted,714),count(accepted,654)
    u0,u1=count(allids,714),count(allids,654)
    excluded_all=u0-u1;excluded_accepted=n0-n1
    item=dict(mouse=animal,week=week,all_fields=nf0,retained_fields=nf1,
              excluded_fields_pct=100*(nf0-nf1)/nf0,accepted_714=n0,accepted_654=n1,
              removed_accepted_pct=100*excluded_accepted/n0,all_ids_714=u0,all_ids_654=u1,
              rejected_flagged_pct=100*(excluded_all-excluded_accepted)/excluded_all,
              rejected_remaining_pct=100*(u1-n1)/u1,
              V714_mm3=float(accepted['V_um3_714'])/1e9,V654_mm3=float(accepted['V_um3_654'])/1e9,
              density714=float(accepted['density_mm3_714']),density654=float(accepted['density_mm3_654']))
    r=select(s16[0],week=week)
    assert (n0,n1,nf0,nf1)==tuple(int(r[k]) for k in ['accepted_TH_714','accepted_TH_654','fields_714','fields_654'])
    for group in ('flagged','remaining'):
        r=select(s16[1],week=week,field_set=group)
        assert abs(float(r['rejected_percent'])-item['rejected_'+group+'_pct'])<1e-8
    for n in ('714','654'):
        assert abs(item['density'+n]-float(select(s16[2],week=week,channel='TH')['density_'+n+'_per_mm3']))<=.5
    records.append(item)
    profile=select(neu,week=week,target='647_soma',space='MORPHOLOGY_PLUS_RELATIVE_PERCENTILE',zone='inner',qc='UNION_4')
    pairs=[(profile,'fraction_assigned',100,'BASE, NeuN morphology + relative percentile, UNION_4, P10'),
           (select(dapi,analysis='field',feature='volume_um3'),'fraction_'+animal,100,'LOCAL, volume, three occupied planes, within field'),
           (select(photo,week=week,comparator='zero',scope='ge3'),'p_net',100,'LOCAL, qualified vs zero TH overlap, equal depth >=3 within field'),
           (select(nn,week=week,qc='UNION_4',relation='NeuN_NeuN'),'median_um',1,'LOCAL, strict pooled distances over eligible objects within mouse'),
           (select(nn,week=week,qc='UNION_4',relation='TH_NeuN_other'),'median_um',1,'LOCAL, strict pooled distances; own qualified NeuN partner excluded')]
    for metric,(row,key,scale,rule) in zip(names,pairs):
        v0,v1=[float(row[key+'_'+n])*scale for n in ('714','654')]
        ref=select(s16[3],week=week,metric=metric)
        assert all(abs(v-float(ref[k]))<=.0051 for v,k in [(v0,'value_714'),(v1,'value_654')])
        changes.append(dict(mouse=animal,week=week,metric=metric,estimate714=v0,estimate654=v1,delta=v1-v0,
                            unit='percentage points' if scale==100 else 'micrometres',definition=rule))
write('Fig6_ABC.csv',records);write('Fig6_D.csv',changes)
# Verify archived panel-e inputs against the independently exported full cohort.
import math
biology=read('source','animal-domains.csv')
markers=['TH','NeuN','DAPI']
e_rows=[]
for marker in markers:
    for i,week in enumerate(weeks):
        key=dict(week=week,channel=marker,domain='GEOMETRIC',zone='whole',min_z=3,donor='',donor_qc='ALL_IDS')
        obj=dict(mouse_id='M'+str(i+1),week=week,marker=marker)
        for flag,stage in [('ALL_IDS','all'),('UNION_4','accepted')]:
            b=select(biology,**key,qc=flag)
            v=select(den,**key,qc=flag,branch='LOCAL')
            for k in ('N','V_um3','density_mm3','fields_expected','fields_observed'):
                assert math.isclose(float(b[k]), float(v[k+'_714']), rel_tol=1e-10)
            assert b['state']==v['state_714']=='OBSERVED'
            assert int(b['fields_expected'])==int(b['fields_observed'])==records[i]['all_fields']
            n=int(float(b['N']))
            vol=float(b['V_um3'])*1e-9
            assert math.isclose(n/vol,float(b['density_mm3']),rel_tol=1e-10)
            assert math.isclose(vol,records[i]['V714_mm3'],rel_tol=1e-10)
            if stage=='all':
                obj.update(animal=b['animal'],fields=int(b['fields_observed']),V_mm3=vol)
            else:
                assert obj['animal']==b['animal'] and math.isclose(obj['V_mm3'],vol,rel_tol=1e-10)
            obj['N_'+stage]=n
            obj['density_'+stage+'_mm3']=n/vol
        obj['retained_pct']=100*obj['N_accepted']/obj['N_all']
        assert 0<obj['retained_pct']<=100
        e_rows.append(obj)
assert len(e_rows)==12
assert e_rows[9]['density_all_mm3']>e_rows[11]['density_all_mm3']
assert e_rows[9]['density_accepted_mm3']<e_rows[11]['density_accepted_mm3']
write('Fig6_E.csv',e_rows)
plt.rcParams.update({'font.family':'DejaVu Sans','font.size':8.5,'axes.linewidth':.8,
                     'svg.fonttype':'none','svg.hashsalt':'compass20-sensitivity','pdf.fonttype':42,
                     'text.color':'#262e33','axes.edgecolor':'#536066','xtick.labelcolor':'#31393c','ytick.labelcolor':'#31393c'})
ink='#30393c';muted='#536066';line='#a7acaf';brown='#8B604C';teal='#34636C';purple='#6E6080'
shapes=['o','s','^','D']; aliases=['M1','M2','M3','M4']
class Page:
    def __init__(self,height):
        self.h=height;self.f=plt.figure(figsize=(160/25.4,height/25.4),facecolor='white')
    def text(self,x,y,label,**kw):
        return self.f.text(x/160,1-y/self.h,label,va='top',**kw)
    def head(self,x,y,k,label):
        self.text(x,y,k,fontsize=11,weight='bold')
        self.text(x+5,y,label,fontsize=9.6,weight='bold')
    def axis(self,x,y,w,h,lim,ticks):
        ax=self.f.add_axes([x/160,1-(y+h)/self.h,w/160,h/self.h])
        ax.spines[['right','top','left']].set_visible(False)
        ax.tick_params(axis='y',length=0,pad=3,labelsize=8.5)
        ax.tick_params(axis='x',length=2.5,color=muted,pad=2,labelsize=8)
        ax.set_xlim(lim);ax.set_xticks(ticks);ax.set_axisbelow(True);ax.grid(axis='x',color='#e0e4e6',lw=.8)
        ax.xaxis.set_major_formatter(FuncFormatter(lambda x,pos:f'{x:g}'.replace('-','−').replace('.',',')))
        return ax
    def rows(self,x,y,w,h,lim,ticks):
        ax=self.axis(x,y,w,h,lim,ticks);ax.set_yticks(range(4),aliases);ax.set_ylim(3.55,-.55);return ax
    def symbol(self,x,y,shape,fill,color=brown):
        self.f.add_artist(Line2D([x/160],[1-y/self.h],transform=self.f.transFigure,marker=shape,ms=4.8,
                          mfc=color if fill else 'white',mec=color if fill else ink,mew=1,ls=''))
    def key(self,x,y,l1,l2,separation):
        self.symbol(x,y+1.6,'o',False);self.text(x+2.7,y,l1,fontsize=8)
        self.symbol(x+separation,y+1.6,'o',True);self.text(x+separation+2.7,y,l2,fontsize=8)
    def save(self,name):
        for ext in ('svg','png','pdf'):
            self.f.savefig(root/f'{name}.{ext}',dpi=600,facecolor='white',
                           **({'metadata':{'Date':None}} if ext=='svg' else {'metadata':{'CreationDate':None}} if ext=='pdf' else {}))
        plt.close(self.f)
def dot(ax,x,y,i,color,fill=True,ms=4.8):
    ax.plot(x,y,marker=shapes[i],ms=ms,mec=color,mew=.95,
            mfc=color if fill else 'white',ls='',zorder=4,clip_on=False)
def pair(ax,i,x,y,color=brown):
    ax.plot([x,y],[i,i],color=line,lw=1)
    dot(ax,x,i,i,ink,False);dot(ax,y,i,i,color)
def decimal(v,places=1):
    return f'{v:.{places}f}'.replace('.',',').replace('-','−')
fig=Page(139)
fig.text(1,1,'Исключение 60 полей при неизменном отборе масок (UNION_4)',fontsize=10.4,weight='bold')
fig.head(1,8,'a','Доля выбывших полей и TH-ID, %')
fig.key(7,14,'Поля','Принятые TH-ID',16)
ax=fig.rows(11,19,60.5,18.5,(-.5,15),[0,5,10,15])
for i,r in enumerate(records):
    dot(ax,r['excluded_fields_pct'],i-.11,i,ink,False);dot(ax,r['removed_accepted_pct'],i+.11,i,brown)
fig.text(6,43.8,'Выбыло 8,4% объёма и 1,0% принятых TH-ID.',fontsize=8)
fig.head(81,8,'b','Доля отклонённых TH-ID, %')
fig.key(87,14,'Остальные поля','Отмеченные поля',32)
ax=fig.rows(92,19,62,18.5,(67,100),[70,80,90,100])
for i,r in enumerate(records):pair(ax,i,r['rejected_remaining_pct'],r['rejected_flagged_pct'])
fig.text(86,43.8,'В 60 полях — 4,2% всех отклонённых TH-ID.',fontsize=8)
fig.head(1,51,'c','Плотность TH⁺-тел')
fig.text(6,56.5,'Тысяч обнаружений/мм³')
ax=fig.rows(10,65,31,22,(-1,46),[0,15,30,45])
ax.text(1.11,1.04,'Δ, %',transform=ax.transAxes,fontsize=8.4)
for i,r in enumerate(records):
    x=r['density714'];y=r['density654']
    ax.plot([x/1000,y/1000],[i-.18,i+.18],color=line,lw=1)
    dot(ax,x/1000,i-.18,i,ink,False);dot(ax,y/1000,i+.18,i,brown)
    ax.text(1.11,i,'+'+decimal(100*(y/x-1)),transform=ax.get_yaxis_transform(),va='center',fontsize=8.4)
fig.key(5,94,'714 полей','654 поля',22)
fig.head(58,51,'d','Изменения индивидуальных оценок')
fig.text(63,56.5,'654 поля минус 714 полей')
for j,(shape,k) in enumerate(zip(shapes,aliases)):
    x=111+11.7*j;fig.symbol(x,58.1,shape,True,ink);fig.text(x+2.4,56.5,k,fontsize=8)
for keys,labels,rect,lim,ticks,unit in [(names[:3],['Доля NeuN с назначенным профилем','P(большее DAPI-ядро ярче)','P(TH-сигнал выше с партнёром)'],[121.5,60.9,32.5,16.3],(-2.2,2.2),[-2,0,2],'п.п.'),
        (names[3:],['NeuN → другое NeuN-тело','TH → другое NeuN-тело'],[121.5,82,32.5,10.8],(-.25,.25),[-.2,0,.2],'мкм')]:
    ax=fig.axis(*rect,lim,ticks);ax.set_yticks(range(len(labels)),labels)
    ax.set_ylim(len(labels)-.45,-.55);ax.axvline(0,color=muted,ls='--',lw=1)
    for j,key in enumerate(keys):
        for i,w in enumerate(weeks):
            val=next(row['delta'] for row in changes if row['week']==w and row['metric']==key)
            ax.plot(val,j+[-.345,-.115,.115,.345][i],marker=shapes[i],ms=3.45,mec='white',mew=.28,mfc=ink,ls='',zorder=4,clip_on=False)
    fig.text(119,rect[1]+rect[3]+.7,unit,fontsize=8.5,ha='right')
m1=max(abs(r['delta']) for r in changes if r['unit']=='percentage points');m2=max(abs(r['delta']) for r in changes if r['unit']=='micrometres')
fig.text(59,94,f'|Δ| до {decimal(m1,2)} п.п. и {decimal(m2,2)} мкм',fontsize=8.3)
fig.f.add_artist(Line2D([1/160,159/160],[1-99.5/fig.h]*2,transform=fig.f.transFigure,color='#acb6b9',lw=.8))
fig.head(1,102,'e','Отбор масок в 714 полях')
fig.text(59,102.5,'Тысяч масок/мм³',fontsize=8.5)
fig.symbol(94,104,'o',False)
fig.text(96.5,102.5,'До отбора',fontsize=8)
fig.symbol(120,104,'o',True,ink)
fig.text(122.5,102.5,'После UNION_4',fontsize=8)
for j,(marker,c) in enumerate(zip(markers,[brown,teal,purple])):
    x0=10.5+52*j
    lim=150 if j<2 else 400
    ticks=[0,50,100,150] if j<2 else [0,100,200,300,400]
    fig.text(x0+20,108,marker,ha='center',color=c,weight='bold',fontsize=9)
    ax=fig.rows(x0,113.1,40,19.5,(0,lim),ticks)
    for i,r in enumerate(e_rows[4*j:4*j+4]):
        x=r['density_all_mm3']/1000
        y=r['density_accepted_mm3']/1000
        pair(ax,i,x,y,c)
        if marker=='DAPI':
            for n,dx,anchor in ((x,-22,'right'),(y,22,'left')):
                ax.text(n+dx,i,decimal(n,0),fontsize=8,va='center',ha=anchor,color=ink,bbox=dict(facecolor='white',edgecolor='none',pad=.95),zorder=5)
fig.save('Fig6')
