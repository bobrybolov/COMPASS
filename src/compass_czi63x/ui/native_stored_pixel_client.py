"""One explicit stored-array uint16 sample over the authenticated bounded chunk reader."""
from dataclasses import dataclass
from hashlib import sha256
from pathlib import Path
import json
import math

from compass_czi63x.contracts import canonical, require, ContractError
from compass_czi63x.native_stored_pixel import NativeStoredPixelRequest, NativeStoredPixelSample
from .foundation_client import ClientError
from .native_member_byte_reader import (
    NativeMemberByteAttempt, NativeMemberByteReader, NativeMemberByteReadResult,
    _BudgetClient, transport_limits)


def check(condition, message, code="UI_STORED_PIXEL_CONTEXT_MISMATCH", status=409):
    require(condition, message, code=code, status=status)


@dataclass(frozen=True)
class NativeStoredPixelAttempt:
    original: object
    request: NativeStoredPixelRequest
    chunk_attempt: NativeMemberByteAttempt
    transport_json: str

    @classmethod
    def capture(cls, *, original, member_index, stored_x, stored_y, max_member_bytes,
                max_output_bytes, max_transport_calls, per_call_seconds, max_elapsed_seconds):
        request = NativeStoredPixelRequest.from_dict(dict(
            schema_version="native-stored-pixel-request/1",
            header_request=original.presentation.request.to_dict(),
            member_index=member_index, stored_x=stored_x, stored_y=stored_y,
            max_member_bytes=max_member_bytes, max_output_bytes=max_output_bytes))
        derived = request.chunk_request(header=original.presentation.view).to_dict()
        limits = transport_limits(max_transport_calls=max_transport_calls,
            per_call_seconds=per_call_seconds, max_elapsed_seconds=max_elapsed_seconds)
        chunk = NativeMemberByteAttempt.capture(original=original,
            **{k:derived[k] for k in ("member_index", "byte_offset", "byte_count",
                "max_member_bytes", "max_output_bytes")}, **limits)
        return cls(original, request, chunk, canonical(limits))

    @property
    def key(self):
        return sha256(canonical(dict(pixel_request=self.request.to_dict(),
            chunk_attempt=self.chunk_attempt.key, transport=self.transport_json)).encode()).hexdigest()

    def validated(self):
        check(type(self.request) is NativeStoredPixelRequest
            and type(self.chunk_attempt) is NativeMemberByteAttempt,
            "Нужны исходные typed запросы значения и байтов.")
        options = self.request.to_dict()
        rebuilt = type(self).capture(original=self.original,
            **{k:options[k] for k in ("member_index", "stored_x", "stored_y",
                "max_member_bytes", "max_output_bytes")}, **json.loads(self.transport_json))
        self.chunk_attempt.validated()
        check(self.request.data_json == rebuilt.request.data_json
            and self.chunk_attempt.key == rebuilt.chunk_attempt.key
            and self.transport_json == rebuilt.transport_json,
            "Полный исходный запрос значения или контекст изменён.",
            code="UI_STORED_PIXEL_ATTEMPT_CHANGED")
        return rebuilt


@dataclass(frozen=True)
class NativeStoredPixelPresentation:
    attempt: NativeStoredPixelAttempt
    chunk: NativeMemberByteReadResult
    sample: NativeStoredPixelSample

    @classmethod
    def parse(cls, *, attempt, chunk):
        attempt = attempt.validated()
        check(type(chunk) is NativeMemberByteReadResult,
            "Нужен независимый результат bounded byte Reader.")
        presentation = chunk.presentation.validated()
        options = attempt.chunk_attempt.request.to_dict()
        size = attempt.original.presentation.view.to_dict()["report"]["members"][
            options["member_index"]]["storage"]["size_bytes"]
        calls = chunk.transport_calls
        check(presentation.attempt.key == attempt.chunk_attempt.key
            and chunk.endpoint == attempt.original.endpoint
            and type(chunk.cache_generation) is int
            and chunk.cache_generation == attempt.original.cache_generation
            and type(calls) is int and 1 <= calls <= json.loads(attempt.transport_json)["max_transport_calls"]
            and type(chunk.declared_server_full_member_read_bytes) is int
            and chunk.declared_server_full_member_read_bytes == size,
            "Байты, диапазон или полный контекст относятся к другому запросу.",
            code="UI_STORED_PIXEL_CHUNK_CHANGED")
        sample = NativeStoredPixelSample.from_chunk(request=attempt.request,
            header=attempt.original.presentation.view, chunk_view=presentation.view)
        check(len(sample.data_json.encode()) <= options["max_output_bytes"],
            "Полное представление значения превышает явный предел.",
            code="UI_STORED_PIXEL_OUTPUT_LIMIT", status=413)
        rebuilt_chunk = NativeMemberByteReadResult(presentation, chunk.endpoint,
            chunk.cache_generation, calls, chunk.declared_server_full_member_read_bytes)
        return cls(attempt, rebuilt_chunk, sample)

    def validated(self):
        check(type(self.attempt) is NativeStoredPixelAttempt
            and type(self.sample) is NativeStoredPixelSample,
            "Нужно исходное typed представление значения.")
        rebuilt = type(self).parse(attempt=self.attempt, chunk=self.chunk)
        sample = NativeStoredPixelSample.from_dict(self.sample.to_dict(),
            request=rebuilt.attempt.request, header=rebuilt.attempt.original.presentation.view,
            chunk_view=rebuilt.chunk.presentation.view)
        check(self.sample.data_json == sample.data_json,
            "Отдельно сохранённое значение отличается от исходных байтов.",
            code="UI_STORED_PIXEL_SAMPLE_CHANGED")
        return rebuilt


@dataclass(frozen=True)
class NativeStoredPixelReadResult:
    presentation: NativeStoredPixelPresentation


@dataclass(frozen=True)
class NativeStoredPixelReader:
    client: object
    profile_root: Path

    def read(self, *, original, member_index, stored_x, stored_y, max_member_bytes,
             max_output_bytes, max_transport_calls, per_call_seconds, max_elapsed_seconds,
             monotonic, selection_guard, previous=None):
        try:
            check(callable(monotonic) and callable(selection_guard),
                "Нужны явные часы и чистая проверка выбранного контекста.",
                code="UI_STORED_PIXEL_GUARD_REQUIRED", status=400)
            start = monotonic()
            try:
                valid = type(start) in (int, float) and math.isfinite(start)
            except OverflowError:
                valid = False
            check(valid, "Нужно конечное монотонное начало.",
                code="UI_BYTE_CLOCK_INVALID", status=400)
            attempt = NativeStoredPixelAttempt.capture(original=original,
                member_index=member_index, stored_x=stored_x, stored_y=stored_y,
                max_member_bytes=max_member_bytes, max_output_bytes=max_output_bytes,
                max_transport_calls=max_transport_calls, per_call_seconds=per_call_seconds,
                max_elapsed_seconds=max_elapsed_seconds)
            previous_chunk = None
            if previous is not None:
                check(type(previous) is NativeStoredPixelReadResult
                    and type(previous.presentation) is NativeStoredPixelPresentation
                    and previous.presentation.attempt.key == attempt.key,
                    "Предыдущее значение относится к другому полному запросу.",
                    code="UI_STORED_PIXEL_PREVIOUS_CHANGED")
                previous_chunk = previous.presentation.validated().chunk
            fence = _BudgetClient(self.client, self.profile_root, attempt.chunk_attempt,
                selection_guard, monotonic, start)
            fence.verify_local()
            fence.guard()
            first = True
            def original_start_clock():
                nonlocal first
                if first:
                    first = False
                    return start
                current = fence.now()
                check(current >= fence.last, "Монотонные часы отступили на границе Reader.",
                    code="UI_BYTE_CLOCK_INVALID")
                fence.last = current
                return current
            # Seed the Reader with the outer start. Capture/previous-validation
            # time consumes the same total budget; 200/304 options stay immutable.
            chunk = NativeMemberByteReader(self.client, self.profile_root).read(
                original=original, **{k:attempt.chunk_attempt.request.to_dict()[k]
                    for k in ("member_index", "byte_offset", "byte_count",
                        "max_member_bytes", "max_output_bytes")},
                **json.loads(attempt.transport_json), monotonic=original_start_clock,
                selection_guard=selection_guard, previous=previous_chunk)
            presentation = NativeStoredPixelPresentation.parse(attempt=attempt, chunk=chunk).validated()
            result = NativeStoredPixelReadResult(presentation)
            fence.verify_local()
            fence.guard()
            attempt.validated()
            fence.check_time()
            return result
        except ContractError as exc:
            raise ClientError(exc.code, exc.message_ru, status=exc.status) from exc
        except (ValueError, TypeError, KeyError, AttributeError, RecursionError) as exc:
            raise ClientError("UI_STORED_PIXEL_ORIGINALS_INVALID",
                "Исходные данные или полное значение не подтверждены.") from exc
