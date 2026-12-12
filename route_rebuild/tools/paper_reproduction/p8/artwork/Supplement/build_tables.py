"""Reproduce the electronic Supplement from its portable CSVs. --extract refreshes inputs."""
import argparse, csv, hashlib, json, statistics, re
from collections import defaultdict
from pathlib import Path
from statistics import mean

HERE = Path(__file__).resolve().parent
MARKERS = {'488_soma':'TH', '647_soma':'NeuN', 'DAPI_nucleus':'DAPI'}
WEEKS = ('1','4','6','8')
DESCR = {
'S4f_TH':'Размеченные TH⁺-тела, исходная проверка LOCAL и BASE при историческом G0',
'S17A_models':'Начальные и итоговые веса, доза и исход подбора. G0 на 8 TRAIN для нового опыта',
'S17A_sites':'8 TRAIN и 16 CHECK, позиции, каналы, приобретённые Z и дайджест CZI',
'S17A_legacy':'Отдельный кумулятивный опыт. Стартовые веса A получены на паре M3/M4',
'S17B_epochs':'Внутренняя проверка на отложенных TRAIN. AP50 и AP75 по каждому участку и эпохе',
'S17B_fields':'Наименьшие разности с BASE по каждому участку и пределы допуска',
'S17B_curve':'Средние показатели XY в каждой точке внутреннего подбора. НД для финальной эпохи',
'S17C_fields':'Один CHECK × канал × доступный режим. 3D AP, полнота, доля верных, ошибки числа',
'S17D_by_mouse':'Суммы по 4 CHECK на мышь для AP, среднее абсолютных ошибок полей для MAE',
'S17D_density':'Девять размеченных плоскостей и защищённая рамка. Объём, число и ошибка по мыши',
'S17D_summary':'Равный вес каждой мыши. Плотности в обнаружениях/мм³',
'S17D_scope':'Сравнение всех локальных моделей и 11 моделей с адаптивно выбранной эпохой',
'S17D_resources':'Разметка, выпущенные модели и доступность сопоставимого хронометража',
'S18A_morphology':'Морфометрия всех пригодных объектов. Числа, медианы, квартили и расхождения с GT',
'S18A_matched':'Морфометрия одних и тех же GT-объектов при взаимно однозначном соответствии обеих моделей',
'S18B_masks':'Объём объединения масок, заполнение области и совпадение с GT',
'S18B_overlap':'Пересечения масок каналов, объём и IoU',
'S18C_links':'Направление, число объектов, знаменатель доли, доля и её отклонение от GT',
'S18C_F1':'Совпадение конкретных геометрических пар с референсом GT',
'S18D_density':'Число опорных точек на объём объединения донорских масок, обнаружения/мм³',
'S18E_mice':'Шесть зависимых разностей между мышами, по измерениям и режимам',
'S18E_mice_summary':'Сводка расхождений шести парных разностей с GT',
'S18E_density_pairs':'Разности условных плотностей для шести пар мышей',
'S18E_mixed':'Ретроспективная комбинация локальных TH и общих NeuN/DAPI, сводка',
'S18E_mixed_links':'Та же комбинация весов, направленные связи',
'S18E_mixed_density':'Та же комбинация весов, якоря на объём донорских масок',
'S18E_mixed_overlap':'Та же комбинация весов, объёмы пересечений',
'S18E_equal_mouse':'Сводка геометрических измерений. Каждая из четырёх мышей имеет равный вес'}
def read(p):
    with p.open(encoding='utf-8-sig',newline='') as f: return list(csv.DictReader(f))
def write(path,rows):
    rows=list(rows)
    with path.open('w',encoding='utf-8',newline='') as f:
        out=csv.DictWriter(f,fieldnames=list(rows[0]));out.writeheader();out.writerows(rows)

def extract(dest,archive,pooled,fixed,repo):
    fx=fixed/'server/results'; bio=fixed/'BIOLOGY_comparison_20261212'; density=fixed/'P10_comparison_20261212'
    ad=pooled/'results'; inputs=repo/'01_plan'; dest.mkdir(parents=True,exist_ok=True)
    filemap={'S4f_TH':repo/'09_submission/revision_17/figure_sources/Fig1/data/TH_transitions.csv',
        'S17B_epochs':fixed/'TRAIN_AP_by_epoch.csv','S17B_fields':fixed/'TRAIN_AP_by_field.csv','S17B_curve':ad/'training_curve.csv',
        'S17D_density':density/'BY_MOUSE.csv','S17D_summary':density/'SUMMARY.csv'}
    for key,name in {'S18A_morphology':'MORPHOMETRY','S18A_matched':'MATCHED_MORPHOMETRY','S18B_masks':'MASK_VOLUMES',
        'S18B_overlap':'OVERLAP_VOLUMES','S18C_links':'CORRESPONDENCES','S18C_F1':'ASSOCIATION_SCORES','S18D_density':'CONDITIONAL_DENSITY',
        'S18E_mice':'BETWEEN_MOUSE_CONTRASTS','S18E_mice_summary':'BETWEEN_MOUSE_SUMMARY','S18E_density_pairs':'CONDITIONAL_DENSITY_CONTRASTS',
        'S18E_mixed':'MIXED_SUMMARY','S18E_mixed_links':'MIXED_ASSOCIATIONS','S18E_mixed_density':'MIXED_CONDITIONAL_DENSITY',
        'S18E_mixed_overlap':'MIXED_OVERLAP_VOLUMES','S18E_equal_mouse':'SUMMARY_EQUAL_MOUSE'}.items():filemap[key]=bio/(name+'.csv')
    for key,p in filemap.items():write(dest/(key+'.csv'),read(p))
    roster=read(inputs/'ADAPTIVE_YX_2_VS_8_TRAIN_ROSTER_20261211.csv')
    keys='mouse week role field marker field_key target scene_id czi_sha256 core_Z_0based W_normalization_Z_0based spacing_zyx_um W_source_sha256 GT_source_sha256 CHECK_volume_GT_sha256'.split()
    write(dest/'S17A_sites.csv',({k:r[k] for k in keys} for r in roster))
    assert len(roster)==72 and not ({r['czi_sha256'] for r in roster if r['role']=='TRAIN'} & {r['czi_sha256'] for r in roster if r['role']=='CHECK'})
    old=read(repo/'07_tables/data/four_technical_server_20261127_v2/check/model_exposure.csv')
    keys='model target initialization additional_updates cumulative_finetune_updates current_stage_animals inherited_stage_animals updates_per_epoch optimizer_restart weights_sha256'.split()
    write(dest/'S17A_legacy.csv',({k:r[k] for k in keys} for r in old if r['model'] in ('A','B3600','B7200','C','D')))
    local=read(inputs/'ADAPTIVE_YX_2_VS_8_TRAIN_REUSE_20261211.csv'); fixedrep=json.loads((fixed/'server/TRAIN_COMPLETE.json').read_text())
    decisions={}
    for target in MARKERS:
        report_path=pooled/'models'/target/'training-report.json'
        report=json.loads(report_path.read_text())
        assert report['state']=='NO_INNER_GAIN' and report['model'] is None and report['CHECK_used'] is False
        decisions[target]=report['state']
    assert fixedrep['CHECK_used'] is False and fixedrep['epochs']==100
    new=read(fx/'fields.csv'); baseline=read(ad/'fields.csv')
    g0={r['marker']:r['G0_sha256'] for r in new}; model_rows=[]
    for r in local:
        q={'week':r['week'],'marker':r['marker'],'variant':'LOCAL','initial':r['base_sha256'],'mode':r['local_mode'],'TRAIN_fields':2,'CHECK_fields':4,
            'selected_or_fixed_epochs':r['release_epochs'],'final_updates':r['final_updates'],'final_sha256':r['model_sha256'],'input':'W','G0_8TRAIN_sha256':g0[r['marker']],'outcome':'WEIGHTS_RELEASED','inner_decision':r['historical_search_result']}
        model_rows.append(q)
        model_rows.append(dict(q,variant='BASE',mode='cpsam_v2',TRAIN_fields=0,selected_or_fixed_epochs='',final_updates=0,final_sha256=r['base_sha256'],outcome='PRETRAINED',inner_decision=''))
        model_rows.append(dict(q,variant='FIXED100', mode='FIXED_100',TRAIN_fields=8,selected_or_fixed_epochs=100,final_updates=fixedrep['updates_per_channel'],final_sha256=fixedrep['weights'][r['target']],inner_decision=''))
        model_rows.append(dict(q,variant='POOLED_ADAPTIVE',mode='ADAPTIVE',TRAIN_fields=8,CHECK_fields=0,selected_or_fixed_epochs='',final_updates='',final_sha256='',outcome=decisions[r['target']],inner_decision=decisions[r['target']]))
    write(dest/'S17A_models.csv',model_rows)
    rows=[]
    for r in baseline:
        if r['variant'] not in ('BASE_Z8','LOCAL_Z8'):continue
        v=json.loads(r['volume']);row={'week':r['week'],'field':r['case'],'marker':MARKERS[r['target']],'variant':r['variant'].split('_')[0],'N_GT':r['N_GT'],'N_pred':r['N_pred'],'P10_GT':r['P10_N_GT'],'P10_pred':r['P10_N_pred'],'volume_um3':r['volume_um3'],'P10_volume_um3':r['P10_volume_um3']}
        for t in (50,75):
            for k in ['TP','FP','FN','precision','recall','value']:row[f'AP{t}_{k}']=v[f'AP{t}_{k}']
        rows.append(row)
    for r in new:
        row={'week':r['week'],'field':r['field'],'marker':r['marker'],'variant':'FIXED100','N_GT':r['fixed_N_GT'],'N_pred':r['fixed_N_pred'],'P10_GT':r['fixed_P10_N_GT'],'P10_pred':r['fixed_P10_N_pred'],'volume_um3':r['fixed_volume_um3'],'P10_volume_um3':r['fixed_P10_volume_um3']}
        l=next(a for a in rows if (a['week'],a['field'],a['marker'],a['variant'])==(r['week'],r['field'],r['marker'],'LOCAL'))
        assert int(l['N_GT'])==int(row['N_GT']) and int(l['N_pred'])==int(r['local_N_pred'])
        for t in (50,75):
            for k in ['TP','FP','FN']:row[f'AP{t}_{k}']=int(r[f'fixed_AP{t}_{k}']);assert int(l[f'AP{t}_{k}'])==int(r[f'local_AP{t}_{k}'])
            tp,fp,fn=[row[f'AP{t}_{k}'] for k in ('TP','FP','FN')]
            for k,den in [('precision',tp+fp),('recall',tp+fn),('value',tp+fp+fn)]:row[f'AP{t}_{k}']=tp/den if den else ''
        rows.append(row)
    for r in rows:
        for from_,gt,pred in [('FULL_9Z','N_GT','N_pred'),('P10','P10_GT','P10_pred')]:r['count_error_'+from_]=int(r[pred])-int(r[gt])
    write(dest/'S17C_fields.csv',rows)
    groups=defaultdict(list)
    for r in rows:groups[(r['week'],r['marker'],r['variant'])].append(r)
    indiv=[]
    for (week,m,v),chunk in groups.items():
        assert len(chunk)==4
        row=dict(week=week,marker=m,variant=v,fields=len(chunk))
        for t in (50,75):
            tp,fp,fn=[sum(int(x[f'AP{t}_{k}']) for x in chunk) for k in ('TP','FP','FN')]
            row.update({f'AP{t}_TP':tp,f'AP{t}_FP':fp,f'AP{t}_FN':fn,f'AP{t}':tp/(tp+fp+fn),f'precision{t}':tp/(tp+fp),f'recall{t}':tp/(tp+fn)})
        for dom,vol in [('FULL_9Z','volume_um3'),('P10','P10_volume_um3')]:
            err=[r['count_error_'+dom] for r in chunk]
            row['signed_error_'+dom]=sum(err);row['MAE_'+dom]=mean(map(abs,err));row['density_error_mm3_'+dom]=1e9*sum(err)/sum(float(r[vol]) for r in chunk)
        indiv.append(row)
    write(dest/'S17D_by_mouse.csv',indiv);scopes=[]
    for scope in ('ALL_LOCAL','ADAPTIVE_LOCAL_ONLY'):
        for m in ['TH','NeuN','DAPI']:
            for v in ['BASE','LOCAL','FIXED100']:
                g=[r for r in indiv if r['marker']==m and r['variant']==v and not(scope=='ADAPTIVE_LOCAL_ONLY' and m=='NeuN' and r['week']=='4')]
                scopes.append(dict(scope=scope,marker=m,variant=v,mice=len(g),fields=len(g)*4,**{k:mean(r[k] for r in g) for k in ['AP50','AP75','recall50','precision50','MAE_FULL_9Z','MAE_P10']}))
    write(dest/'S17D_scope.csv',scopes)
    write(dest/'S17D_resources.csv',[dict(variant=v,distinct_TRAIN_fields_per_channel=tr,distinct_CHECK_fields_per_channel=ck,final_weights=n,manual_annotation_minutes='ND',inference_seconds='ND',timing_basis='NO_PAIRED_TIMING') for v,tr,ck,n in [('LOCAL',8,16,12),('FIXED100',8,16,3),('POOLED_ADAPTIVE',8,0,0)]])
    receipt={n:hashlib.sha256(p.read_bytes()).hexdigest() for n,p in filemap.items()}
    for n,p in {'local and fixed per CHECK':fx/'fields.csv','BASE and LOCAL per CHECK':ad/'fields.csv','local roster':inputs/'ADAPTIVE_YX_2_VS_8_TRAIN_REUSE_20261211.csv','field roster':inputs/'ADAPTIVE_YX_2_VS_8_TRAIN_ROSTER_20261211.csv','legacy exposure':repo/'07_tables/data/four_technical_server_20261127_v2/check/model_exposure.csv','fixed training':fixed/'server/TRAIN_COMPLETE.json'}.items():receipt[n]=hashlib.sha256(p.read_bytes()).hexdigest()
    for target in MARKERS:receipt['adaptive training '+target]=hashlib.sha256((pooled/'models'/target/'training-report.json').read_bytes()).hexdigest()
    (dest.parent/'input_sha256.json').write_text(json.dumps(receipt,ensure_ascii=False,indent=2)+'\n')

def workbook(data,path):
    import openpyxl
    from openpyxl.styles import Alignment,Font,PatternFill
    from openpyxl.utils import get_column_letter
    book=openpyxl.Workbook(); index=book.active;index.title='Указатель'
    index.append(['Лист','Измерение и область применения','Строк данных'])
    for name,descr in DESCR.items():
        rows=read(data/(name+'.csv')); index.append([name,descr,len(rows)]);index.cell(index.max_row,1).hyperlink=f"#'{name}'!A1";index.cell(index.max_row,1).style='Hyperlink'
        ws=book.create_sheet(name);ws.append(list(rows[0]));cols=list(rows[0]); widths=[len(k) for k in cols]
        for r in rows:
            vals=[]
            for j,k in enumerate(cols):
                v=r[k]; widths[j]=max(widths[j],len(v))
                if re.fullmatch(r'-?(?:\d+(?:\.\d*)?|\.\d+)(?:[eE][+-]?\d+)?',v) and len(v)<30:v=float(v) if re.search(r'[.eE]',v) else int(v)
                vals.append(None if v=='' else v)
            ws.append(vals)
        for col,w in enumerate(widths,1):ws.column_dimensions[get_column_letter(col)].width=min(45,max(13,w+2))
        ws.freeze_panes='C2';ws.auto_filter.ref=ws.dimensions
    index.column_dimensions['A'].width=24;index.column_dimensions['B'].width=105;index.column_dimensions['C'].width=16;index.freeze_panes='A2'
    for ws in book:
        for c in ws[1]:c.fill=PatternFill('solid',fgColor='274958');c.font=Font(name='Calibri',size=11,color='FFFFFF',bold=True);c.alignment=Alignment(wrap_text=True,vertical='center')
        ws.row_dimensions[1].height=30
    book.save(path)
if __name__=='__main__':
    arg=argparse.ArgumentParser();arg.add_argument('--data',type=Path,default=HERE/'tables');arg.add_argument('--workbook',type=Path,default=HERE.parent/'tables_S17_S18.xlsx')
    arg.add_argument('--extract',action='store_true');arg.add_argument('--repo',type=Path,default=HERE.parents[2]);arg.add_argument('--archive',type=Path);arg.add_argument('--fixed',type=Path);arg.add_argument('--pooled',type=Path)
    opt=arg.parse_args()
    if opt.extract:extract(opt.data,opt.archive,opt.pooled,opt.fixed,opt.repo)
    workbook(opt.data,opt.workbook)
