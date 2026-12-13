"""Addressed, asynchronous catalogue preview; no training starts from this screen."""

from .learning_gui_support import language_bar,bounded_header,label as route_label,reason
from .ui_text import ui, join_text, diagnostic
from pathlib import Path
from PySide6.QtCore import Qt,Signal
from PySide6.QtWidgets import QVBoxLayout, QHBoxLayout, QHeaderView, QSplitter
from .qt_text import text_value, QDialog, QLabel, QLineEdit, QWidget, QFileDialog, QTableWidget, QTableWidgetItem, QTextBrowser, QTreeWidget, QTreeWidgetItem
from .qt_text import QCheckBox, QInputDialog
from .adaptive_ui import Task
from . import experiment_manager as E,learning_catalog as C
from .learning_ui import NAMES,button,readonly_table,keep_dialog
from .core import TARGETS


def shown(value):
    return '—' if value is None else str(value)


def source_counts(rows):
    counts={role:len({(r['project_id'],r['native_identity']) for r in rows if r['role']==role}) for role in ('TRAIN','CHECK')}
    return ui('{0} TRAIN + {1} CHECK стеков · {2} поканальных единиц', (counts['TRAIN']), (counts['CHECK']), (len(rows)))


def facts_text(row,facts,gaps):
    if 'weights' in row:
        lines=[NAMES[row['target']]+' · '+row['route'],
               ui('Веса: ')+row['weights']['sha256'],ui('Карта: ')+row['card']['sha256'],
               ui('Архитектура: ')+row['model_kind'],
               ui('Текущий шаг: {0} эпох · {1} обновлений', (shown(facts.get('epochs'))), (shown(facts.get('updates')))),
               ui('TRAIN текущего шага: ')+join_text(', ', (s['scene_id'] for s in facts.get('current_TRAIN',[]))),
               ui('Привязка исходных TRAIN: ')+str(facts.get('current_TRAIN_evidence','UNKNOWN')),
               ui('Предшественник: ')+str(row.get('parent_model_id') or ui('BASE, согласно исходной карте')),
               ui('Предшественники выбора: ')+(join_text(', ', (row.get('selection_model_ids',[]))) or ui('Не заявлены')),
               ui('История: ')+(ui('подтверждена') if row['exposure']['history_known'] else ui('неполная · ANCESTRY_UNKNOWN')),
               ui('CHECK для выбора алгоритмом: ')+str(facts.get('CHECK_algorithm_selection','UNKNOWN')),
               ui('Использование CHECK человеком: ')+str(facts.get('CHECK_human_use','UNKNOWN')),
               ui('Фиксированная доза: доступна при совместимом маршруте и среде.'),
               ui('Адаптивная проверка: ')+(ui('проверяется по новым TRAIN') if row['exposure']['history_known'] else ui('WAIT_TRAIN_VALIDATION · требуется полная история либо BASE.'))]
    else:
        lines=[row['scene_id']+' · '+NAMES[row['target']]+' · '+row['role'],
               ui('Биологический n: ')+row['biological_unit_id'],ui('Проект: ')+row['project_id'],
               ui('Приобретённые Z принятой GT: ')+join_text(', ', (map(str,row['geometry']['source_z']))),
               ui('Полный исходный Z: ')+str(row.get('acquisition',{}).get('source_z',ui('SYN / не закреплён'))),
               ui('Закреплённые native selectors: ')+str(row.get('acquisition',{}).get('selectors',ui('SYN / не закреплены'))),
               ui('Шаг Z/Y/X, мкм: ')+str(row['geometry']['spacing_zyx_um']),
               'GT: '+str(facts.get('reference','READY')),
               ui('Полнота CORE: ')+str(facts.get('complete_core','UNKNOWN')),
               ui('Основание полноты: ')+str(facts.get('reference_completion','SYN fixture')),
               ui('Связь ID между Z: ')+(ui('подтверждена') if row['provenance'].get('volume_IDs_confirmed') else ui('не подтверждена · объёмная ветвь удерживается')),
               'W/GT: '+row['data']['sha256'],
               'GT release: '+(join_text(', ', (facts.get('release_sha256',[]))) or ui('Закреплённый snapshot / SYN')),
               'Native acquisition: '+row['native_identity']]
    if facts.get('volume_authority_sha256'):
        lines.append(ui('Подтверждение ID по Z · SHA-256 ')+facts['volume_authority_sha256'])
    return join_text('\n', (lines+[ui('Пробелы: ')+(join_text(', ', (gaps)) or ui('Не обнаружены в проверенном scope')),
                            ui('Научная и биологическая квалификация учитываются отдельно.')]))


def source_view(root,row,*,prepared=None):
    from .learning_data import arrays
    image,labels,_=arrays(root,row) if prepared is None else prepared
    source=dict(row,id=row.get('id') or C.source_id(E.read(root),row))
    metadata=dict(source,variant=ui('Принятая GT'))
    unit=dict(schema='compass.catalog-source-view/1',source=source,geometry=row['geometry'],binding=dict(route='XY'),
              label_space='GLOBAL_3D' if row['provenance'].get('volume_IDs_confirmed') else 'INDEPENDENT_XY')
    return [dict(row=metadata,unit=unit,image=image,truth=labels,labels=labels)]


class CatalogDialog(QDialog):
    imported=Signal(object)
    progress=Signal(str)
    def __init__(self,root,kind,parent=None,*,project_id=None,path=None,snapshot=None):
        super().__init__(parent);self.root=Path(root).resolve();self.kind=kind;self.project_id=project_id
        self.task=None;self.preview=None;self.views=[];self.result=None;self.weight_locations={}
        self.value=snapshot if snapshot is not None else E.read(root)
        self.setWindowTitle(ui('COMPASS · каталог · ')+('TRAIN / CHECK' if kind=='SOURCES' else ui('модели и происхождение')));self.resize(1170,800)
        layout=QVBoxLayout(self);self.language_selector=language_bar(self,layout)
        pid=E.canonical(self.value,project_id) if project_id else None
        label=self.value['projects'][pid]['title'] if pid else ui('проект указан в коллекции')
        self.address=QLabel(self.value['title']+' · '+label+'\n'+str(self.root));self.address.setWordWrap(True);layout.addWidget(self.address)
        line=QHBoxLayout();layout.addLayout(line);self.path=QLineEdit(str(path or ''));self.path.setObjectName('catalogPath');line.addWidget(self.path,1)
        self.pick_button=button(ui('Выбрать принятый набор…'),self.pick,line)
        self.inspect_button=button(ui('Проверить и показать состав'),self.inspect,line);self.inspect_button.setObjectName('catalogInspect')
        self.proof_row=QWidget();proof_line=QHBoxLayout(self.proof_row)
        proof_line.setContentsMargins(0,0,0,0)
        self.volume_authority=QLineEdit();self.volume_authority.setObjectName('catalogVolumeAuthority')
        self.volume_authority.setClearButtonEnabled(True)
        self.volume_authority.setPlaceholderText(ui('Для архивов XY · квитанция объёмных ID или исходный bundle.json Mac (необязательно)'))
        proof_line.addWidget(self.volume_authority,1)
        button(ui('Подтверждение ID по Z…'),self.pick_authority,proof_line)
        self.proof_row.setVisible(kind=='SOURCES');layout.addWidget(self.proof_row)
        self.channel_filter=QWidget()
        selection=QHBoxLayout(self.channel_filter);selection.setContentsMargins(0,0,0,0)
        layout.addWidget(self.channel_filter);selection.addWidget(QLabel(ui('Каналы приёма')))
        self.channel_checks={}
        for target in TARGETS:
            check=QCheckBox(NAMES[target]);check.setChecked(True);check.setObjectName('catalogChannel'+target)
            check.toggled.connect(self.invalidate);self.channel_checks[target]=check;selection.addWidget(check)
        selection.addStretch(1)
        saved=QHBoxLayout();layout.addLayout(saved)
        self.saved_button=button(ui('Открыть последнюю сохранённую проверку'),self.restore,saved)
        self.link_button=button(ui('Указать сохранённые веса выбранного канала…'),self.link_weight,saved);self.link_button.setVisible(kind=='MODELS')
        self.project_button=button(ui('Входы текущего проекта…'),self.project_sources,saved);self.project_button.setVisible(kind=='SOURCES' and project_id is not None)
        self.status=QLabel(ui('Проверка закрепляет копии входов, но не меняет состав эксперимента. Обучение не запускается.'));self.status.setWordWrap(True);layout.addWidget(self.status)
        split=QSplitter(Qt.Vertical);layout.addWidget(split,1)
        self.table=QTableWidget(0,6);self.table.setHorizontalHeaderLabels([ui('Стек / канал'),ui('Роль / маршрут'),ui('GT / веса'),ui('Z / эпохи'),ui('История / 3D'),ui('Готовность')])
        bounded_header(self.table,5)
        readonly_table(self.table);self.table.setSelectionBehavior(QTableWidget.SelectRows);split.addWidget(self.table)
        self.tree=QTreeWidget();self.tree.setHeaderLabels([ui('Происхождение текущего шага и предшественников')]);split.addWidget(self.tree);self.tree.setVisible(kind=='MODELS')
        self.detail=QTextBrowser();split.addWidget(self.detail);split.setSizes([260,120,200])
        self.table.itemSelectionChanged.connect(self.selected)
        actions=QHBoxLayout();layout.addLayout(actions)
        self.view_button=button(ui('Открыть принятую W / GT · XY / XZ / YZ'),self.open_source,actions);self.view_button.setEnabled(False)
        self.apply_button=button(ui('Добавить готовые единицы в каталог'),self.apply,actions);self.apply_button.setObjectName('catalogApply');self.apply_button.setEnabled(False)
        self.close_button=button(ui('Закрыть'),self.close,actions);self.progress.connect(self.status.setText)
        self.path.textChanged.connect(self.invalidate)
        self.path.textChanged.connect(lambda *_:self.volume_authority.clear())
        self.volume_authority.textChanged.connect(self.invalidate)

    def pick_authority(self):
        path=QFileDialog.getOpenFileName(self,ui('Подтверждение ID по Z…'),filter='JSON (*.json)')[0]
        if path:self.volume_authority.setText(path)

    def invalidate(self,*_):
        self.preview=None;self.apply_button.setEnabled(False);self.view_button.setEnabled(False)
        self.table.setRowCount(0);self.tree.clear();self.detail.clear()
        self.status.setText(ui('Проверьте выбранный состав перед добавлением.'))
        self.inspect_button.setEnabled(any(check.isChecked() for check in self.channel_checks.values()))

    def pick(self):
        path=QFileDialog.getOpenFileName(self,ui('Принятый набор / коллекция / RETURN_INDEX'),filter='JSON (*.json)')[0]
        if path:self.path.setText(path)

    def work(self,fn,accept):
        if self.task:return
        for w in (self.path,self.proof_row,self.pick_button,self.inspect_button,self.apply_button,self.view_button,self.close_button,self.saved_button,self.link_button,self.project_button,*self.channel_checks.values()):w.setEnabled(False)
        task=Task(fn,self);self.task=task
        task.done.connect(accept);task.failed.connect(lambda e:self.status.setText(ui('Не принято: ')+diagnostic(e)))
        def finished():
            if self.task is task:self.task=None
            task.deleteLater()
            for w in (self.path,self.proof_row,self.pick_button,self.close_button,self.saved_button,self.link_button,self.project_button,*self.channel_checks.values()):w.setEnabled(True)
            self.inspect_button.setEnabled(any(check.isChecked() for check in self.channel_checks.values()))
            self.apply_button.setEnabled(bool(self.preview and (self.preview['sources'] or self.preview['models'])))
            self.selected()
        task.finished.connect(finished);task.start()

    def inspect(self):
        self.invalidate();self.status.setText(ui('Проверяются SHA, роли, полнота GT и основания моделей…'))
        root=self.root;path=self.path.text();pid=self.project_id;kind=self.kind;weights=dict(self.weight_locations)
        targets=tuple(t for t,check in self.channel_checks.items() if check.isChecked())
        authority=self.volume_authority.text().strip() or None
        self.work(lambda:C.prepare(root,kind,path,project_id=pid,weights=weights,targets=targets,volume_authority=authority,
            progress=lambda **v:self.progress.emit(ui('Проверено: ')+str(v.get('completed',0))+' / '+str(v.get('total','—'))+' · '+str(v.get('scene',v.get('target',''))))),self.prepared)

    def prepared(self,preview):
        self.preview=preview
        # Sort presentation together with its proof, without changing the sealed preview.
        order={target:i for i,target in enumerate(NAMES)}
        pairs=list(zip(preview['sources']+preview['models'],preview['details']))
        pairs.sort(key=lambda pair:(0 if pair[0].get('role')=='TRAIN' else 1 if 'data' in pair[0] else 2,
            pair[0].get('project_id',''),pair[0].get('scene_id',''),order[pair[0]['target']]))
        self.rows=[row for row,_ in pairs];self.row_details=[detail for _,detail in pairs]
        self.table.setRowCount(len(self.rows)+len(preview['missing']));self.tree.clear()
        model_ids={row['id']:chosen for row,chosen in zip(preview['models'],preview.get('model_ids',[]))}
        for i,(row,detail) in enumerate(pairs):
            facts=detail['facts'];gaps=detail['missing'];model='weights' in row
            values=[NAMES[row['target']] if model else row['scene_id']+' · '+NAMES[row['target']],row['route'] if model else row['role'],
                ui('Веса проверены') if model else facts.get('reference','READY'),shown(facts.get('epochs')) if model else len(row['geometry']['source_z']),
                (ui('Подтверждена') if row['exposure']['history_known'] else ui('Неполная · ANCESTRY_UNKNOWN')) if model else (ui('3D ID подтверждены') if row['provenance'].get('volume_IDs_confirmed') else ui('Только XY до подтверждения ID')),
                join_text(', ', (gaps)) or ui('Готово')]
            for j,text in enumerate(values):
                item=QTableWidgetItem(text_value(text));item.setToolTip(text_value(text));self.table.setItem(i,j,item)
            if model:
                top=QTreeWidgetItem(self.tree,[NAMES[row['target']]+' · '+model_ids.get(row['id'],row['id'])[:12]])
                QTreeWidgetItem(top,[ui('Текущий TRAIN: ')+join_text(', ', (s['scene_id'] for s in facts.get('current_TRAIN',[])))])
                QTreeWidgetItem(top,[ui('Исходные веса: ')+str(row.get('parent_model_id') or ui('BASE (заявлен картой)'))])
                QTreeWidgetItem(top,[ui('Предшественники выбора: ')+(join_text(', ', (row.get('selection_model_ids',[]))) or ui('Не заявлены'))])
                QTreeWidgetItem(top,[ui('Полнота истории: ')+(ui('Подтверждена') if row['exposure']['history_known'] else ui('Неполная · ANCESTRY_UNKNOWN'))])
        for i,gap in enumerate(preview['missing'],len(self.rows)):
            for j,text in enumerate([str(gap.get('scene',''))+' · '+NAMES.get(gap.get('target'),str(gap.get('target',''))),gap.get('role','—'),ui('Карта сохранена') if gap.get('card_archive') else ui('Не готово'),shown(gap.get('declared_epochs')),gap['state'],gap['reason']]):self.table.setItem(i,j,QTableWidgetItem(text_value(text)))
        self.tree.setVisible(bool(preview['models']));self.tree.expandAll()
        s=preview['summary'];self.status.setText(ui('Готово: {0}; {1} моделей; недоступно: {2}. Размер основных объектов: {3:.1f} МиБ. Состав изменится после «Добавить». Обучение не запускается.',
                    (source_counts(preview['sources'])), (s['ready_models']), (s['missing']), (s['bytes'] / 1024 ** 2)))
        if self.table.rowCount():self.table.selectRow(0)
        self.selected()

    def restore(self):
        self.invalidate()
        def restored(value):
            self.path.setText(value['origin'])
            self.volume_authority.setText(value.get('volume_authority') or '')
            self.weight_locations=dict(value.get('weight_locations',{}))
            for target,check in self.channel_checks.items():
                check.setChecked(target in value.get('selected_targets',TARGETS))
            self.prepared(value)
            self.status.setText(ui('Сохранённая проверка · ')+value['id'][:12]+ui('. Перед первым добавлением проверяются актуальность и исходные SHA.'))
        self.work(lambda:C.saved_preview(self.root,self.kind,project_id=self.project_id),restored)

    def project_sources(self):
        project=self.value['projects'][self.project_id]
        def discover():
            context=E.project_context(project['directory']);rows=[]
            for title,key in [(ui('TRAIN проекта'),'training_manifest'),(ui('CHECK проекта'),'check_manifest')]:
                path=context.get(key)
                if path and Path(path).is_file():rows.append((title,path))
            return rows
        def found(rows):
            if not rows:self.status.setText(ui('В проекте ещё нет зарегистрированных входов TRAIN/CHECK. Можно указать принятый набор через «Выбрать».'));return
            labels=[title+' · '+str(Path(path).parent.name) for title,path in rows]
            choice,ok=QInputDialog.getItem(self,ui('Готовые входы проекта'),ui('Набор'),labels,editable=False)
            if ok:self.path.setText(rows[labels.index(choice)][1]);self.status.setText(ui('Вход проекта выбран. Нажмите «Проверить и показать состав».'))
        self.work(discover,found)

    def link_weight(self):
        i=self.table.currentRow()
        if not self.preview or not 0<=i<self.table.rowCount():return
        item=self.rows[i] if i<len(self.rows) else self.preview['missing'][i-len(self.rows)]
        target=item.get('target')
        if not target:return
        path=QFileDialog.getOpenFileName(self,ui('Сохранённые веса ')+NAMES[target]+ui(' · SHA будет проверен'),filter=ui('Веса (*.pt *.pth);;Все файлы (*)'))[0]
        if path:
            self.weight_locations[target]=path;self.invalidate();self.status.setText(ui('Адрес весов выбран. Нажмите «Проверить и показать состав»: SHA должен совпасть с исходной картой.'))

    def selected(self):
        i=self.table.currentRow();ready=self.preview and 0<=i<len(getattr(self,'rows',[]))
        self.view_button.setEnabled(bool(ready and not self.task and 'data' in self.rows[i]))
        self.link_button.setEnabled(bool(not self.task and self.preview and self.preview.get('weight_relocation_allowed')))
        if ready:
            d=self.row_details[i];self.detail.setPlainText(facts_text(self.rows[i],d['facts'],d['missing']))
        elif self.preview and i>=len(self.rows):
            gap=self.preview['missing'][i-len(self.rows)]
            self.detail.setPlainText(gap['reason']+'\n'+str(gap.get('registered_weight_file',''))+ui('\nОжидаемый SHA весов: ')+str(gap.get('expected_weights_sha256','—'))+
                (ui('\nИсходная карта сохранена. Заявлено: ')+str(gap.get('declared_epochs'))+ui(' эпох; ')+str(gap.get('declared_updates'))+ui(' обновлений. TRAIN: ')+join_text(', ', (map(str,gap.get('declared_TRAIN',[]))))+ui('\nФактические веса не допущены. Обучение от этой записи недоступно.') if gap.get('card_archive') else ''))

    def open_source(self):
        i=self.table.currentRow()
        if not self.preview or not 0<=i<len(self.rows) or 'data' not in self.rows[i]:return
        row=self.rows[i];root=self.root
        def ready(prepared):
            from .learning_viewer import Viewer
            dialog=keep_dialog(self.views,Viewer(root,[row],self,prepared=prepared));dialog.resize(1180,840);dialog.setWindowTitle(dialog.windowTitle()+' · '+row['role']);dialog.show()
        self.work(lambda:source_view(root,row),ready)

    def apply(self):
        if not self.preview:return
        root=self.root;preview=self.preview
        def accepted(value):
            self.result=value;self.imported.emit(value)
            self.status.setText((ui('Повторный импорт · состав сохранён. ') if value['idempotent'] else ui('Каталог сохранён новой редакцией. '))+source_counts(preview['sources'])+ui('; моделей: {0}. Обучение не запущено.', (len(value['model_ids']))))
        self.work(lambda:C.apply(root,preview),accepted)

    def busy(self):return bool(self.task and self.task.isRunning())
    def reject(self):
        if not self.busy():super().reject()
    def closeEvent(self,event):
        if self.busy():event.ignore();return
        for view in list(self.views):view.close()
        super().closeEvent(event)


class RecordDialog(CatalogDialog):
    """Inspect an already frozen source/model offline; no import transaction."""
    def __init__(self,root,row,parent=None):
        model='weights' in row
        super().__init__(root,'MODELS' if model else 'SOURCES',parent,project_id=row.get('project_id'))
        for w in (self.path,self.proof_row,self.pick_button,self.inspect_button,self.apply_button,self.saved_button,self.link_button,self.project_button):w.hide()
        self.channel_filter.hide()
        self.setWindowTitle(ui('COMPASS · сохранённые основания ')+(ui('модели') if model else 'TRAIN / CHECK'))
        def read():
            from .learning_catalog_contracts import model_proofs,read_evidence
            proofs=model_proofs(root,self.value,row) if model else []
            proof=max(proofs,key=lambda v:(v['verified_facts'].get('current_TRAIN_evidence')=='VERIFIED',
                                          -len(v['missing']),len(v['files']))) if proofs else read_evidence(root,row)
            facts=proof['verified_facts'] if proof else {}
            if model:
                from .remote_contracts import read_json
                E.checked(root,row['weights']);card=read_json(E.checked(root,row['card']))
                if not proof:
                    sources=card.get('source_TRAIN',[])
                    facts=dict(epochs=card.get('epochs'),updates=card.get('updates'),source_TRAIN=sources,
                        current_TRAIN=[dict(scene_id=self.value['sources'].get(s,{}).get('scene_id',s)) for s in sources],
                        current_TRAIN_evidence='DECLARED_IN_REGISTERED_CARD',CHECK_algorithm_selection=card.get('CHECK_used','UNKNOWN'),CHECK_human_use='UNKNOWN')
            else:E.checked(root,row['data'])
            return dict(sources=[] if model else [row],models=[row] if model else [],missing=[],details=[dict(facts=facts,missing=proof['missing'] if proof else [])],
                        proof_ids=[v['id'] for v in proofs],
                        summary=dict(ready_sources=0 if model else 1,ready_models=1 if model else 0,missing=0,bytes=row['weights' if model else 'data']['bytes']))
        self.work(read,self.prepared)

    def prepared(self,preview):
        super().prepared(preview)
        self.status.setText(ui('Сохранённые неизменяемые основания. Для просмотра сервер и первоначальный каталог не требуются.'))
        for model in preview['models']:
            parent=self.tree.topLevelItem(0)
            for proof_id in preview.get('proof_ids',[]):
                QTreeWidgetItem(parent,[ui('Проверенный комплект оснований · ')+proof_id])
            for ancestor in E.lineage(self.value,model['id'])[1:]:
                branch=QTreeWidgetItem(parent,[ui('Предок: ')+ancestor['id']+' · '+ancestor['target']])
                QTreeWidgetItem(branch,[ui('Текущий TRAIN предка: ')+join_text(', ', (ancestor['exposure']['source_identities']))])
                QTreeWidgetItem(branch,[ui('Предшественники выбора: ')+(join_text(', ', (ancestor.get('selection_model_ids',[]))) or ui('Нет'))])
            self.tree.expandAll()
