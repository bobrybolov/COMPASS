"""Pure provisional source draft bound to independently captured copy originals; no IO/submission."""
from dataclasses import dataclass
from compass_czi63x.cached_source_declaration import (CachedSourceDeclarationRequest,
    CachedSourceDeclarationDraft,prepare_cached_source_declaration)
from compass_czi63x.contracts import canonical
from .foundation_client import ClientError
from .input_copy_location_presentation import CopyLocationOriginal,CopyLocationPresentation


@dataclass(frozen=True)
class CachedSourceDraftAttempt:
    original:CopyLocationOriginal
    location:CopyLocationPresentation
    request:CachedSourceDeclarationRequest

    @classmethod
    def capture(cls,*,original,location,request):
        try:
            if (not isinstance(original,CopyLocationOriginal)
                or not isinstance(location,CopyLocationPresentation)
                or not isinstance(request,CachedSourceDeclarationRequest)):
                raise ValueError("independent original task/location and complete explicit request required")
            original=original.validated()
            location=CopyLocationPresentation.parse(location.snapshot,original=original)
            request=CachedSourceDeclarationRequest.from_dict(request.to_dict());r=request.to_dict()
            expected={"copy_task":original.task.to_dict(),
                "location_request":original.location_request.to_dict(),
                "location":location.location.to_dict(),"biological_project_id":original.request.project_id}
            if any(r[k]!=v for k,v in expected.items()):
                raise ValueError("request differs from separately captured original task/recorded location")
            return cls(original,location,request)
        except (ValueError,TypeError,KeyError,AttributeError,RecursionError) as error:
            raise ClientError("UI_INVALID_CACHED_SOURCE_ORIGINAL",
                "Нужны независимый исходный task, точное записанное наблюдение и все явные параметры декларации.") from error

    def validated(self):
        return type(self).capture(original=self.original,location=self.location,request=self.request)

    @property
    def key(self):
        return self.original.key+(self.location.snapshot.revision,self.request.sha256)


@dataclass(frozen=True)
class CachedSourceDraftPresentation:
    attempt:CachedSourceDraftAttempt
    draft:CachedSourceDeclarationDraft

    @classmethod
    def parse(cls,value,*,attempt):
        try:
            if not isinstance(attempt,CachedSourceDraftAttempt):raise ValueError("original absent")
            attempt=attempt.validated()
            draft=CachedSourceDeclarationDraft.from_dict(value).require_request(attempt.request)
            return cls(attempt,draft)
        except (ValueError,TypeError,KeyError,AttributeError,RecursionError) as error:
            raise ClientError("UI_INVALID_CACHED_SOURCE_DRAFT",
                "Декларация не соответствует полному исходному запросу; verified/import claims запрещены.") from error

    @classmethod
    def build(cls,attempt):
        attempt=attempt.validated()
        return cls.parse(prepare_cached_source_declaration(attempt.request).to_dict(),attempt=attempt)

    @property
    def rows(self):
        d=self.draft.to_dict();r=d["command"]["payload"]["record"]
        return (("Состояние","Предварительный источник [PROVISIONAL]; не отправлен [NOT_SUBMITTED]"),
            ("Проект",self.attempt.original.request.project_id),
            ("ID source revision / registry",r["id"]+" / "+r["registry_id"]),
            ("Записанный locator",r["locator"]),
            ("Размер / mtime_ns",str(r["size_bytes"])+" / "+str(r["mtime_ns"])),
            ("Хеш источника","Не установлен [null]"),("Read receipt","Не установлен [null]"),
            ("Reader — предполагаемый",r["reader"]["name"]+" / "+r["reader"]["version"]+" [INTENDED_NOT_EXECUTED]"),
            ("Причина отсутствия proof",r["reason_code"]),
            ("Workspace guard — исходный",d["required_workspace_revision"]),
            ("Registry CAS — задан явно",d["command"]["expected_revision"]+" [NOT_REVALIDATED]"),
            ("Записанное место / текущие bytes","RECORDED_OBSERVATION_NOT_REVALIDATED / NOT_REVALIDATED"),
            ("Регистрация / импорт / массивы","NOT_PERFORMED / NOT_GRANTED / NOT_GRANTED"),
            ("Native format / наука","NOT_RUN / NOT_RUN"),
            ("Происхождение","Полный task/plan/location request/stat/hash origin и причина сохранены без усечения."))

    @property
    def provenance_text(self):
        return self.draft.to_dict()["command"]["payload"]["reason"]
