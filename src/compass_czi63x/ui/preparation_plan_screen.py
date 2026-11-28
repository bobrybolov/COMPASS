"""Compose current S05 with a separate document-only pending-plan card."""
from .preparation_panel import PreparationPanel
from .preparation_plan_panel import PreparationPlanPanel
from .foundation_client import ClientError
from dataclasses import dataclass
from compass_czi63x.sources import load_profile
from .preparation_plan_preview import PreparationPreviewContext
from .preparation_plan_preview_panel import PreparationPlanPreviewPanel
from .preparation_plan_language import error_text

@dataclass(frozen=True)
class _PreparationContext:
    base_result: tuple
    profile: object
    workspace: object


class PreparationPlanScreen(PreparationPanel):
    def __init__(self,*args,**kwargs):
        super().__init__(*args,**kwargs)
        self.pending_plan=PreparationPlanPanel()
        self.tabs.addTab(self.pending_plan,"Как устроена подготовка")
        self.plan_preview=PreparationPlanPreviewPanel(self.client,history=self.history)
        self.tabs.addTab(self.plan_preview,"Описание выбранного плана")
        self.profile_combo.setToolTip(self.profile_combo.itemText(0))
        self.profile_combo.setItemText(0,"Профиль обработки ещё не подключён")

    def refresh(self):
        if hasattr(self,"pending_plan"):
            self.pending_plan.clear();self.pending_plan.phase="CONTEXT_LOADING"
            self.pending_plan.state_label.setText(
                "Чтение текущего source context; preparation plan/значения NOT_PROVIDED.")
        if hasattr(self,"plan_preview"):
            self.plan_preview.clear()
        super().refresh()
        self.state_label.setToolTip(self.state_label.text())
        self.state_label.setText("Получаем сведения о проекте и описание метода…")

    def _read_context(self,project):
        result=super()._read_context(project)
        profile=load_profile(self.profile_reader.root,
                             expected_fingerprint=self.profile_reader.expected_fingerprint)
        remote=self.profile_reader()
        if (profile.project_id!=remote.project_id or profile.profile_sha256!=remote.profile_sha256
                or profile.source_fingerprint!=remote.source_fingerprint):
            raise ClientError("UI_PREPARATION_PROFILE_MISMATCH",
                              "Local source profile отличается от authenticated source profile.")
        workspace=self.client.workspace_identity(namespace_id=profile.project_id,
            source_fingerprint=profile.source_fingerprint,environment_kind=result[0].environment_kind)
        return _PreparationContext(result,profile,workspace)

    def set_preparation_request(self,request):
        # Called only by an explicit upstream producer; never infer geometry/channel/project.
        self.plan_preview.set_original_request(request)

    def _done(self,token,result):
        captured=result if isinstance(result,_PreparationContext) else None
        super()._done(token,captured.base_result if captured else result)
        if token!=self.active or not self.history.accepts(token[2]) or token[0]!="context":
            return
        self.source_label.setToolTip(self.source_label.text())
        self.source_label.setText(
            "Описание подготовки P05 3.0 и геометрия P04 0.4 закреплены. Выполнение не подтверждено.")
        self.environment_label.setToolTip(self.environment_label.text())
        if self.projects.environment_kind=="SYNTHETIC":
            self.environment_label.setText(
                "Тестовые данные (SYNTHETIC). Это пример интерфейса; изображения не обрабатывались.")
        self.state_label.setToolTip("BLOCKED_PREPARATION_ADAPTER; DOCUMENT_ONLY; no numeric executor")
        self.state_label.setText("Доступно описание метода. Для плана выберите проект.")
        try:
            self.pending_plan.bind_definition(
                self.method,project_id=self.history.current.project_id,
                environment_kind=self.projects.environment_kind)
            if captured and self.inventory is not None:
                context=PreparationPreviewContext.capture(profile=captured.profile,
                    biological_project_id=self.history.current.project_id,
                    environment_kind=self.projects.environment_kind,workspace=captured.workspace)
                self.plan_preview.bind_context(context)
                self.state_label.setText(
                    "Доступен просмотр описания плана. Подготовка изображений пока не выполняется.")
        except ClientError as error:
            self.plan_preview.clear()
            self.phase="ERROR";self.state_label.setText(error_text(error,context=True))
            self.state_label.setToolTip(str(error))
            self.result_details.setPlainText(str(error));self._controls()

    def _failed(self,token,error):
        super()._failed(token,error)
        if token!=self.active or not self.history.accepts(token[2]) or token[0]!="context":
            return
        self.plan_preview.clear()
        self.pending_plan.clear();self.pending_plan.phase="CONTEXT_ERROR"
        self.pending_plan.state_label.setText(
            "Сведения о проекте не подтверждены. План и параметры ещё не получены.")
        self.pending_plan.state_label.setToolTip("CONTEXT_ERROR; plan/parameters NOT_PROVIDED [null]")
        self.state_label.setText(error_text(error,context=True))
        self.state_label.setToolTip(str(error))
