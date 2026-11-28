"""Named read-only GUI facts. Unknown is displayed explicitly, never as zero."""
import html,json,math
from pathlib import Path
from .remote_contracts import read_json
from .xy_protocol import recipe_for,RECIPE

def parameter_html(recipe,environment=None):
    optimizer=recipe['optimizer'];controller=recipe['controller'];normal=recipe['profile']['normalization']
    rows=[('Рецепт',recipe['revision']),('Вход','Только приобретённые XY; целевой канал и два нулевых канала'),
        ('Доза','2 TRAIN × 9 XY = 18 изображений; один фрагмент 256 × 256 на посещение'),
        ('Стандартный режим',str(recipe['fixed_epochs'])+' эпох; '+str(recipe['fixed_epochs']*recipe['final_sections_per_epoch'])+' шагов на канал'),
        ('Адаптивный режим','Две взаимные проверки TRAIN каждые 10 эпох; поиск до '+str(recipe['max_epochs'])+' эпох. Затем свежая финальная модель на обоих TRAIN'),
        ('Сохранение','Полное состояние каждые '+str(recipe['checkpoint_epochs'])+' эпох и при паузе'),
        ('Полная модель','CPSAM, FP32; все слои обучаемы; AMP, TF32 и компиляция выключены'),
        ('Случайные последовательности','Отдельные для каждого канала и направления TRAIN' if recipe['revision']!='0.1' else 'Прежние общие смещения рецепта 0.1; сохраняются для совместимости'),
        ('Нормализация','По core и наблюдаемому halo ±2; процентили '+str(normal['percentiles'][0])+'–'+str(normal['percentiles'][1])+'; линейно в float64, с ограничением диапазона. Повторная нормализация моделью выключена'),
        ('Оптимизатор',optimizer['name']+'; batch '+str(recipe['batch_size'])+'; weight decay '+str(optimizer['weight_decay'])),
        ('Скорость обучения','Разогрев '+str(optimizer['warmup_epochs'])+' эпох: '+str(optimizer['warmup_start_lr'])+' → '+str(optimizer['peak_lr'])),
        ('Состояние оптимизатора','β = '+str(optimizer['betas'])+'; ε = '+str(optimizer['eps'])+'; ограничение нормы градиента '+str(optimizer['gradient_global_norm_clip'])+'; foreach и fused выключены'),
        ('Улучшение TRAIN',str(controller['min_improvement']*100)+' п.п. AP50; plateau после '+str(controller['plateau_checks'])+' проверок'),
        ('Снижение LR','В '+str(1/controller['reduction_factor'])+' раза, не более '+str(controller['max_reductions'])+' раз; минимум '+str(controller['min_lr'])),
        ('Ухудшение TRAIN',str(controller['deterioration']*100)+' п.п. в '+str(controller['deterioration_checks'])+' последовательных проверках'),
        ('Выбор финальной дозы','Минимальный прирост '+str(controller['minimum_gain']*100)+' п.п.; допустимая регрессия '+str(controller['max_regression']*100)+' п.п.; допуск к лучшей оценке '+str(controller['tolerance']*100)+' п.п.')]
    labels=dict(batch_size='Размер пакета',resample='Возврат к исходной сетке',channel_axis='Ось каналов',normalize='Повторная нормализация',rescale='Масштаб',diameter='Диаметр',do_3D='Общая 3D динамика',stitch_threshold='Порог сшивки',flow_threshold='Порог потока',cellprob_threshold='Порог вероятности',min_size='Минимальная площадь, пиксели',max_size_fraction='Максимальная доля изображения',niter='Итераций динамики',augment='Аугментация',tile_overlap='Перекрытие плиток',bsize='Размер плитки',compute_masks='Вычислять маски')
    def display(value):
        if value is None:return 'Не задан'
        if type(value) is bool:return 'Включено' if value else 'Выключено'
        return str(value)
    rows.extend(('Сегментация · '+labels.get(k,k),display(v)) for k,v in recipe['profile']['inference'].items())
    note='<p><b>Искусственные данные: проверяется маршрут. Полный Cellpose здесь не выполняется.</b> Ниже показан закреплённый рецепт для реальных данных.</p>' if environment=='SYNTHETIC' else ''
    return '<h3>Закреплённые настройки · только чтение</h3>'+note+'<p>CHECK не подбирает параметры. Раздельная 2D шкала; один биологический образец.</p><table cellpadding="5">'+''.join('<tr><td>'+html.escape(str(k))+'</td><td>'+html.escape(str(v))+'</td></tr>' for k,v in rows)+'</table>'

def cards(root,plan,state,verified=None):
    root=Path(root);result=[]
    check_progress=read_json(root/'check-progress.json') if (root/'check-progress.json').exists() else {}
    for target in plan['targets']:
        folder=root/'targets'/target
        progress=read_json(folder/'progress.json') if (folder/'progress.json').exists() else {}
        report=read_json(folder/'training-report.json') if (folder/'training-report.json').exists() else {};card=report.get('model') or {}
        phase=report.get('state') or progress.get('stage') or 'PENDING';reason=progress.get('reason') or progress.get('error') or progress.get('stop_reason')
        if progress.get('state') in ('FAILED','CANCELLED'):phase=progress['state']
        elif progress.get('state')=='SUCCEEDED' and not card and phase!='NO_INNER_GAIN':phase='WAIT_MODEL_RECEIVE'
        if card:reason=card['selection']['stop_reason']
        elif report.get('selection'):reason=report['selection']['stop_reason']
        if state['state']=='FAILED' and progress.get('stage')=='FAILED':phase='FAILED';reason=state.get('error') or reason
        n=progress.get('sections_per_epoch');update=progress.get('update');committed=progress.get('committed')
        epoch=update/n if update is not None and n else progress.get('epoch')
        saved=committed/n if committed is not None and n else progress.get('saved_epoch')
        if card:epoch=card['epochs'];committed=card['updates'];saved=card['epochs']
        rows=[r for r in verified['rows'] if r['target']==target] if verified else []
        valid=len(rows);planes=sum(len(r['metrics']['planes']) for r in rows)
        errors=[r.get('error') for r in check_progress.values() if r.get('variant')=='FT' and r.get('target')==target and r.get('state')=='FAILED']
        if errors:reason=str(reason or '')+' · CHECK: '+json.dumps(errors,ensure_ascii=False)
        result.append(dict(target=target,phase=phase,epochs=card.get('epochs'),updates=card.get('updates'),CHECK=f'{valid}/4' if verified else 'проверяется',
            fold=progress.get('fold'),epoch=epoch,committed=committed,saved_epoch=saved,lr=card.get('final_learning_rate',progress.get('lr')),
            received_XY=f'{planes}/36' if verified else 'проверяется',GT=f'{planes}/36 XY · проверена' if planes else 'frozen · ожидает CHECK' if plan.get('check_input') else 'SYN reference' if plan['environment_kind']=='SYNTHETIC' else 'не подготовлена',
            reason=json.dumps(reason,ensure_ascii=False) if isinstance(reason,(dict,list)) else reason,sha256=card.get('sha256'),card=card))
    return result
