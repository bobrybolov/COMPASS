"""Single-use checked byte stream for a caller-owned staging sink.

No file/network/process operations. Exhaustion validates the full byte sequence
before a normal StageWriter can seal its payload inventory. Partial consumption
and sink failures never yield a verification record; no artifact is accepted.
"""
from hashlib import sha256

from .contracts import require
from .remote_transfer_bytes import TransferByteCheck, _manifest, _part


class VerifiedTransferStream:
    def __init__(self, parts, *, manifest, expected_manifest_sha256):
        self._manifest, self._file, self._declared = _manifest(
            manifest, expected_manifest_sha256)
        self._parts = parts
        self._started = False
        self._state = "NOT_STARTED"
        self._verification = None
        self._consumed = 0
        self._failure_kind = None

    @property
    def verification(self):
        return self._verification

    @property
    def state(self):
        return self._state

    def snapshot(self):
        return dict(state=self._state, manifest_sha256=self._manifest.revision,
                    supplied_part_count=self._consumed,
                    expected_part_count=len(self._declared),
                    failure_kind=self._failure_kind,
                    byte_verification=self._verification.to_dict()
                        if self._verification is not None else None,
                    permits_artifact_registration=False)

    def chunks(self):
        require(not self._started,
                "Transfer byte stream is single-use; never replay an original reader.",
                code="REMOTE_TRANSFER_STREAM_ALREADY_USED")
        self._started = True
        self._state = "ITERATOR_ALLOCATED"
        return self._iterate()

    def _iterate(self):
        self._state = "STREAMING"
        whole, total = sha256(), 0
        sentinel = object()
        try:
            iterator = iter(self._parts)
            for index, entry in enumerate(self._declared):
                item = next(iterator, sentinel)
                require(type(item) is tuple and len(item) == 2
                        and type(item[0]) is int and item[0] == index,
                        "Every manifest part must be supplied once in index order.",
                        code="REMOTE_TRANSFER_PART_COVERAGE_INVALID")
                payload = item[1]
                _part(payload, declared=entry, content_length=entry["size_bytes"])
                whole.update(payload)
                total += len(payload)
                self._consumed += 1
                yield payload
                del item, payload
            require(next(iterator, sentinel) is sentinel,
                    "Additional bytes beyond the independent manifest.",
                    code="REMOTE_TRANSFER_PART_COVERAGE_INVALID")
            require(total == self._file["size_bytes"],
                    "Actual whole-file size differs.",
                    code="REMOTE_TRANSFER_SIZE_MISMATCH")
            digest = whole.hexdigest()
            require(digest == self._file["sha256"],
                    "Actual whole-file bytes differ from independent SHA256.",
                    code="REMOTE_TRANSFER_WHOLE_HASH_MISMATCH")
            self._verification = TransferByteCheck(
                self._manifest.revision, self._file["file_id"], total,
                digest, len(self._declared), None)
            self._state = "BYTES_VERIFIED"
        except GeneratorExit:
            self._state = "INCOMPLETE"
            raise
        except BaseException as error:
            self._state = "FAILED"
            self._failure_kind = type(error).__name__
            raise
        finally:
            # Never explicitly call the caller iterator's close(), signal or restart.
            self._parts = None
