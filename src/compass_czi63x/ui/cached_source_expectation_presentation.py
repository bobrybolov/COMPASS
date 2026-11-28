"""Explicit declared comparison hash; pure draft only, never current byte proof."""
from dataclasses import dataclass
from compass_czi63x.cached_source_expectation import (
    CachedSourceHashExpectationRequest,CachedSourceHashExpectationDraft,
    prepare_cached_source_hash_expectation)
from .cached_source_presentation import CachedSourceDraftAttempt,CachedSourceDraftPresentation
from .foundation_client import ClientError


@dataclass(frozen=True)
class CachedSourceExpectationAttempt:
    base:CachedSourceDraftAttempt
    request:CachedSourceHashExpectationRequest

    @classmethod
    def capture(cls,*,base,request):
        try:
            if not isinstance(base,CachedSourceDraftAttempt) or not isinstance(request,CachedSourceHashExpectationRequest):
                raise ValueError("independent declaration and explicit comparison hash required")
            base=base.validated()
            request=CachedSourceHashExpectationRequest.from_dict(request.to_dict())
            if request.to_dict()["declaration_request"]!=base.request.to_dict():
                raise ValueError("expectation cannot replace independent declaration")
            return cls(base,request)
        except (ValueError,TypeError,KeyError,AttributeError,RecursionError) as error:
            raise ClientError("UI_INVALID_CACHED_SOURCE_EXPECTATION",
                "Нужны полный исходный запрос и явно введённый исторический хеш для сравнения.") from error

    def validated(self):
        return type(self).capture(base=self.base,request=self.request)

    @property
    def key(self):
        return self.base.key+(self.request.sha256,)


@dataclass(frozen=True)
class CachedSourceExpectationPresentation:
    attempt:CachedSourceExpectationAttempt
    draft:CachedSourceHashExpectationDraft

    @classmethod
    def parse(cls,value,*,attempt):
        try:
            if not isinstance(attempt,CachedSourceExpectationAttempt):raise ValueError("original absent")
            attempt=attempt.validated()
            draft=CachedSourceHashExpectationDraft.from_dict(value).require_request(attempt.request)
            return cls(attempt,draft)
        except (ValueError,TypeError,KeyError,AttributeError,RecursionError) as error:
            raise ClientError("UI_INVALID_CACHED_SOURCE_EXPECTATION_DRAFT",
                "Черновик не соответствует явному ожидаемому хешу; текущие байты не проверены.") from error

    @classmethod
    def build(cls,attempt):
        attempt=attempt.validated()
        return cls.parse(prepare_cached_source_hash_expectation(attempt.request).to_dict(),attempt=attempt)

    @property
    def rows(self):
        # Reuse only presentation labels. The hashless command is not submitted or used as the result.
        base=CachedSourceDraftPresentation.build(self.attempt.base)
        rows=list(base.rows)
        rows=[("Заявленный ожидаемый SHA — не proof",self.attempt.request.to_dict()["declared_expected_sha256"])
            if title=="Хеш источника" else (title,value) for title,value in rows]
        rows.insert(7,("Происхождение ожидаемого SHA","DECLARED_EXPECTATION_FROM_HISTORICAL_COPY_REPORT"))
        rows.insert(8,("Проверка текущих байтов","NOT_RUN; ожидаемое значение — только для будущего сравнения"))
        return tuple(rows)

    @property
    def provenance_text(self):
        return self.draft.to_dict()["command"]["payload"]["reason"]
