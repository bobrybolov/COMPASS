"""One operation card; computation never borrows the transfer progress bar."""

from .ui_text import ui, join_text
import time
from PySide6.QtCore import Qt
from PySide6.QtWidgets import QVBoxLayout, QHBoxLayout, QHeaderView
from .qt_text import source_text, QWidget, QLabel, QProgressBar, QTableWidget, QTableWidgetItem
from .operation_progress import ETA
from .operation_ui_text import STATES, UNITS, caption, problem_text

TARGET_NAMES={'488_soma':'AF488','647_soma':'AF647','DAPI_nucleus':'DAPI'}
STAGES={'PREPARE_TRAIN_ONLY':ui('Подготовка TRAIN'),'BASELINE':ui('Исходные 3D-маски'),
 'INNER':ui('Взаимное обучение'),'VALIDATE_PAIR':ui('3D-проверка TRAIN'),'FINAL':ui('Финальное обучение'),
 'FULL_CPSAM_FORWARD_BACKWARD_ADAMW':ui('Обучение'),'SAVE_GPU_CHECKPOINT':ui('Сохранение'),
 'GPU_CHECKPOINT_SAVED':ui('Сохранено'),'RUNNING_DYNAMICS':ui('Формирование 3D-объектов'),
 'MASKS_COMMITTED':ui('Маски сохранены'),'FLOWS_COMMITTED':ui('Поля сохранены'),
 'WAITING_FOR_PROGRESS':ui('Ожидание сведений'),'PREPARE':ui('Подготовка'),'DONE':ui('Готово'),'NO_INNER_GAIN':ui('Нет улучшения TRAIN')}

STAGES.update(VERIFY_INPUT=ui('Проверка XY входа'),GRAPH_COMMITTED=ui('Граф сохранён'),SOLVE_COMPONENT=ui('Глобальное решение / альтернативы'),USEG_RECONSTRUCTION=ui('uSegment3D · реконструкция'),MASKS_READY=ui('3D маски готовы'),CALIBRATE_TRAIN=ui('Профиль по двум TRAIN'))

def duration(seconds):
    if seconds is None:return ui('пока нет оценки')
    return (str(round(seconds/60))+ui(' мин')) if seconds>=90 else str(round(seconds))+ui(' с')

class OperationProgress(QWidget):
    def __init__(self,parent=None):
        super().__init__(parent);self.estimator=ETA();self.last=None
        layout=QVBoxLayout(self);layout.setContentsMargins(0,0,0,0)
        self.summary=QLabel(ui('Расчёт · выберите задание'));self.summary.setWordWrap(True);layout.addWidget(self.summary)
        self.bar=QProgressBar();self.bar.setRange(0,1000);layout.addWidget(self.bar)
        self.rows=QTableWidget(0,6);self.rows.setHorizontalHeaderLabels([ui('Канал / сцена'),ui('Этап'),ui('Выполнено'),ui('Сохранено'),ui('TRAIN / длительность'),ui('Осталось на этапе')])
        self.rows.setEditTriggers(QTableWidget.NoEditTriggers);self.rows.setSelectionBehavior(QTableWidget.SelectRows)
        self.rows.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeToContents);self.rows.horizontalHeader().setStretchLastSection(True)
        self.rows.setMaximumHeight(190);layout.addWidget(self.rows)
        self.note=QLabel();self.note.setWordWrap(True);layout.addWidget(self.note)
    def clear_snapshot(self):
        self.last = None
        self.estimator.samples.clear()
        self.summary.setText(ui('Расчёт · выберите задание'))
        self.bar.setRange(0, 1000)
        self.bar.reset()
        self.rows.setRowCount(0)
        self.note.clear()

    def show_snapshot(self,snapshot):
        if self.last and self.last.get('id')!=snapshot.get('id'):self.estimator.samples.clear()
        self.last=snapshot;scope=snapshot['scope'];done,total=scope.get('done'),scope.get('total')
        noun=caption(UNITS,scope.get('unit'),ui('единиц'))
        states=scope.get('states')
        if not states and snapshot.get('kind')=='JOB' and snapshot.get('state') in STATES:
            states={snapshot['state']:1}
        blocked=sum(states.get(k,0) for k in ('BLOCKED','UNSCORABLE')) if states else '—'
        failed=states.get('FAILED',0) if states else '—'
        self.summary.setText(ui('Расчёт · ')+(ui('{0} / {1} {2}', done, total, noun) if done is not None and total is not None else ui('счётчик пока неизвестен'))+ui(' · заблокировано {0} · ошибки {1}', (blocked), (failed))+(ui(' · без улучшения TRAIN ')+str(scope['no_gain_targets']) if scope.get('no_gain_targets') else ''))
        if scope.get('unit')=='scenes' and scope.get('registered_scene_total') is not None:self.summary.setText(source_text(self.summary)+ui(' · область ')+str(total)+ui(' из ')+str(scope['registered_scene_total'])+ui(' зарегистрированных сцен'))
        if done is None or total is None:
            self.bar.setRange(0,0)
        else:
            self.bar.setRange(0,1000)
            if total>0:self.bar.setValue(min(1000,int(done*1000/total)))
            else:self.bar.reset()
        rows=snapshot.get('rows',[]);self.rows.setRowCount(len(rows))
        for i,row in enumerate(rows):
            eta=self.estimator.update(row,fence=(snapshot.get('id'),row.get('attempt_id'),row.get('fence')))
            progress='—' if row.get('done') is None else ui('{0} / {1} {2}', row['done'],
                row['total'] if row.get('total') is not None else '—', caption(UNITS,row.get('unit'),ui('единиц')))
            if row.get('epoch') is not None:progress=ui('эпоха {0:.1f} / {1} · ', (row['epoch']), (row.get('epoch_limit') or '—'))+progress
            saved='—' if row.get('committed') is None else str(row['committed'])
            if row.get('saved_epoch') is not None:saved+=ui(' · эпоха {0:.1f}', (row['saved_epoch']))
            training=row.get('fold') or ''
            if row.get('fold_updates'):training+=' · '+join_text(', ', (('A' if f=='A_to_B' else 'B' if f=='B_to_A' else 'final')+':'+str(round(u/(50 if f=='FINAL' else 25),1))+ui('эп') for f,u in row['fold_updates'].items()))
            if row.get('best_AP50') is not None:training+=ui(' · AP50 {0:.3f}', (row['best_AP50']))
            if row.get('selected_epochs') is not None:training+=ui(' · выбрано ')+str(row['selected_epochs'])+ui(' эпох')
            if row.get('native_total') is not None:training=ui('Чтение native ')+str(row.get('native_read') if row.get('native_read') is not None else '—')+' / '+str(row['native_total'])
            stage_key=row.get('stage')
            stage=caption(STAGES,stage_key,ui('Неизвестный этап'))
            if isinstance(stage_key,str) and stage_key.startswith('ORTHOGONAL_'):stage=ui('Плоскости ')+stage_key.split('_')[-1]
            if row.get('source_z') is not None:stage+=' · source Z '+str(row['source_z'])
            if row.get('done') is None and row.get('reported_at') is not None and row.get('state')=='RUNNING':stage+=' · '+duration(max(0,time.time()-row['reported_at']))
            if row.get('state') not in ('RUNNING','LAUNCHING') and stage_key!='NO_INNER_GAIN':
                stage=STATES.get(row.get('state'),stage)
            name=TARGET_NAMES.get(row.get('target'),row.get('target') or ui('Задание'))
            if row.get('scene'):name+=' · '+str(row['scene'])
            if row.get('arm_id'):name+=' · '+row['arm_id'][0]
            values=[name,stage,progress,saved,training or '—',duration(eta)]
            for j,value in enumerate(values):
                item=QTableWidgetItem(value)
                if j==1:
                    problem=problem_text(row.get('error'),reason=row.get('reason') or row.get('stop_reason'))
                    if problem:
                        item.setToolTip(problem)
                self.rows.setItem(i,j,item)
        stamp=snapshot.get('observed_at');age=max(0,time.time()-stamp) if isinstance(stamp,(int,float)) else None
        text=ui('Обновлено {0} с назад',round(age)) if age is not None else ui('Время обновления неизвестно')
        if snapshot.get('detail')=='LEGACY_LIMITED':text+=ui(' · старая версия сервера: подробности недоступны')
        if snapshot.get('detail')=='WAIT_SELECTED_PROGRESS':text+=ui(' · ожидаются подробности выбранной партии')
        storage=next((r.get('storage') for r in rows if r.get('storage')),None)
        if storage:text+=ui(' · оценка пика ')+str(round(storage['peak_bytes']/1024**3,1))+ui(' ГиБ · свободно ')+str(round(storage['available_bytes']/1024**3,1))+ui(' ГиБ')
        if snapshot.get('next_after') is not None:text+=ui(' · показана страница очереди')
        if snapshot.get('environment_kind')=='SYNTHETIC':text+=ui(' · искусственные данные, научная оценка не заявлена')
        if snapshot.get('pipeline'):text+=ui(' · сервер подтверждает вычисление; публикация и полная проверка возврата учитываются в окне конвейера')
        self.note.setText(text)
    def stale(self,message=ui('Связь потеряна')):
        self.estimator.samples.clear();self.note.setText(message+ui(' · показан последний снимок; состояние вычисления неизвестно'))
