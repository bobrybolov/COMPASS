"""S05 pending-plan structure; no RPC, parameter calculation or execution controls."""
import json
from PySide6.QtWidgets import QPlainTextEdit,QTabWidget,QVBoxLayout,QWidget
from .native_scalar_panel import table,fill
from .platform_panel import label
from .foundation_client import ClientError
from .preparation_plan_pending import PendingPreparationDefinition,REPRESENTATIONS

class PreparationPlanPanel(QWidget):
    def __init__(self,parent=None):
        super().__init__(parent);self.definition=None;self.project_id=None
        layout=QVBoxLayout(self)
        self.state_label=label();self.source_label=label();self.scope_label=label()
        for w in (self.state_label,self.source_label,self.scope_label):layout.addWidget(w)
        layout.addWidget(label(
            "PENDING_INPUT_STAGE здесь — определение будущей зависимости, не запись исполненного плана. "
            "Числа будут доступны только по validated stage receipts. Ожидаемый scene×target denominator: NOT_PROVIDED [null]."))
        self.tabs=QTabWidget();layout.addWidget(self.tabs,1)
        stages=QWidget();box=QVBoxLayout(stages)
        self.stages=table(["Порядок определения","Stage ID","Определение","Нужный вход",
                           "Будущее ожидание","Фактические параметры"])
        self.stages.itemSelectionChanged.connect(self._stage_selected)
        box.addWidget(self.stages,2);self.stage_details=QPlainTextEdit();self.stage_details.setReadOnly(True)
        box.addWidget(self.stage_details,1);self.tabs.addTab(stages,"Десять стадий — план не получен")
        self.domains=table(["Домен","Определение","Фактическое значение","Причина"])
        self.tabs.addTab(self.domains,"Пять раздельных доменов")
        self.parameters=table(["Параметр","Источник значения","Стадия","Будущее ожидание","Фактическое значение"])
        self.tabs.addTab(self.parameters,"Параметры — пока null")
        self.roles=table(["Представление","Разрешённая роль"])
        self.tabs.addTab(self.roles,"raw / W / N / M / V")
        self.policy=QPlainTextEdit();self.policy.setReadOnly(True)
        self.tabs.addTab(self.policy,"Границы определения")
        layout.addWidget(label(
            "Prep executor NOT_IMPLEMENTED; запуск закрыт. T17/T18/T19 и T63 не приняты этой карточкой. "
            "SPITFIR400 convergence UNRESOLVED; O06/T34 BLOCKED_NORMALIZATION_PROFILE. "
            "Один physical XY512 на W/V ветвь; без masks/PSF/CHECK fit и новых ручных approvals."))
        self.clear()

    def clear(self):
        self.definition=None;self.project_id=None;self.phase="NOT_BOUND"
        self.state_label.setText("PLAN_NOT_PROVIDED; DOCUMENT_ONLY ещё не привязан. Это не valid-empty.")
        self.source_label.clear();self.scope_label.setText("Проект и namespace: NOT_PROVIDED [null].")
        for w in (self.stages,self.domains,self.parameters,self.roles):w.setRowCount(0)
        self.stage_details.clear();self.policy.clear()

    def bind_definition(self,method,*,project_id=None,environment_kind=None):
        # This entry receives an internal method from the verified document reader, not HTTP data.
        self.clear()
        try:
            definition=PendingPreparationDefinition.from_method(method)
        except ClientError as error:
            self.phase="DEFINITION_ERROR"
            self.state_label.setText(error.code+": определение не подтверждено; план/значения NOT_PROVIDED.")
            raise
        self.phase="DOCUMENT_ONLY"
        self.definition,self.project_id=definition,project_id
        self.state_label.setText("DOCUMENT_ONLY; фактический preparation plan/stage receipts NOT_PROVIDED.")
        self.source_label.setText("\n".join(s+" v"+rev+" / "+sha for s,rev,_,sha in method.sources))
        self.scope_label.setText("Namespace environment: "+(environment_kind or "NOT_PROVIDED")+
            "; проект: "+(project_id or "NOT_PROVIDED")+
            ". Это только контекст просмотра, не source/window/profile acceptance.")
        fill(self.stages,definition.stage_rows());fill(self.domains,definition.domain_rows())
        fill(self.parameters,definition.parameter_rows());fill(self.roles,REPRESENTATIONS)
        self.policy.setPlainText(method.rules+"\n\n"+method.roles)
        self.stage_details.setPlainText("Выберите определение. Actual stage receipt: NOT_PROVIDED [null].")

    def _stage_selected(self):
        row=self.stages.currentRow()
        if self.definition is None or not 0<=row<len(self.definition.method.stages):
            self.stage_details.clear();return
        self.stage_details.setPlainText(
            "DOCUMENT_ONLY: коэффициенты ниже — текст определения, не фактические resolved numbers.\n"+
            json.dumps(json.loads(self.definition.method.stages[row][3]),ensure_ascii=False,indent=2))
