"""Read-only bounded byte cursor for native reader adapters.

This bounds application byte reads/cache, NOT libCZI index/decompression/output
allocations. Native decoding still requires its own admitted process and real
minimum-unit/peak-memory qualification. No arrays or metadata are interpreted.
"""
from collections import OrderedDict
import io
import os
import stat

from .contracts import ContractError, closed, integer, require
from .source_scan import IDENTITY_KEYS, FILE_FLAGS, _identity, _root_identity, _source_parent, eligible_filename, _cancelled


class SourceCursorError(OSError):
    def __init__(self, code, message):
        self.code = code
        super().__init__(message)


class BoundedSourceIO(io.RawIOBase):
    def __init__(self, root, record, *, expected_root, max_file_bytes, max_read_bytes,
                 block_bytes, cache_budget_bytes, cancel=None):
        super().__init__()
        self._fd = None
        self._parent = None
        self._cache = OrderedDict()
        self._cache_bytes = 0
        self._position = 0
        self._physical_bytes = self._logical_bytes = self._hits = self._misses = 0
        self._cancel = cancel
        self._root, self._expected_root = root, dict(expected_root)
        closed(record, {"relative_path", "kind", "eligibility", "reason", "identity"})
        require(record["kind"] == "FILE" and record["eligibility"] == "ELIGIBLE",
                "Нужен eligible regular source record.")
        closed(record["identity"], IDENTITY_KEYS)
        require(all(integer(record["identity"][k]) for k in ("device", "inode", "size_bytes"))
                and all(type(record["identity"][k]) is int for k in ("mtime_ns", "ctime_ns")),
                "Некорректная file identity.")
        self._relative = record["relative_path"]
        require(isinstance(self._relative, str) and eligible_filename(self._relative.rsplit("/", 1)[-1]),
                "Source filename не соответствует import rule.")
        self._identity = dict(record["identity"])
        require(type(max_file_bytes) is int and 0 <= max_file_bytes <= 2**63 - 1,
                "Нужен explicit source byte budget.")
        require(type(max_read_bytes) is int and 1 <= max_read_bytes <= 8 * 1024 * 1024
                and type(block_bytes) is int and 1 <= block_bytes <= max_read_bytes
                and type(cache_budget_bytes) is int and 0 <= cache_budget_bytes <= 64 * 1024 * 1024
                and (cache_budget_bytes == 0 or cache_budget_bytes >= block_bytes),
                "Нужны bounded read/block/cache bytes; 0 явно отключает cache.")
        self.max_read_bytes, self.block_bytes, self.cache_budget_bytes = max_read_bytes, block_bytes, cache_budget_bytes
        if self._identity["size_bytes"] > max_file_bytes:
            raise SourceCursorError("SOURCE_FILE_BYTE_LIMIT", "Source exceeds explicit byte budget.")
        try:
            self._parent = _source_parent(root, self._relative, expected_root)
            self._parent_fd, self._name = self._parent.__enter__()
            self._fd = os.open(self._name, FILE_FLAGS, dir_fd=self._parent_fd)
            self.assert_unchanged()
        except BaseException:
            self.close()
            raise

    def _check(self):
        if self.closed:
            raise ValueError("I/O operation on closed source cursor")
        if _cancelled(self._cancel):
            raise SourceCursorError("SOURCE_READ_CANCELLED", "Source byte read cancelled.")

    def assert_unchanged(self):
        self._check()
        try:
            current = os.fstat(self._fd)
            with _source_parent(self._root, self._relative, self._expected_root) as (parent, name):
                path_info = os.stat(name, dir_fd=parent, follow_symlinks=False)
                same_parent = _root_identity(os.fstat(parent)) == _root_identity(os.fstat(self._parent_fd))
            if (not same_parent or not stat.S_ISREG(current.st_mode) or not stat.S_ISREG(path_info.st_mode)
                    or _identity(current) != self._identity or _identity(path_info) != self._identity):
                raise SourceCursorError("SOURCE_CHANGED", "Source identity changed; cached bytes invalid.")
        except (OSError, ContractError) as exc:
            self._cache.clear()
            self._cache_bytes = 0
            if isinstance(exc, SourceCursorError):
                raise
            raise SourceCursorError("SOURCE_CHANGED_OR_UNAVAILABLE", "Source path/identity no longer confirmed.") from exc

    def readable(self):
        return not self.closed

    def writable(self):
        return False

    def seekable(self):
        return not self.closed

    def fileno(self):
        raise io.UnsupportedOperation("Raw fd is private; adapters must use bounded byte reads.")

    def tell(self):
        self._check()
        return self._position

    def seek(self, offset, whence=io.SEEK_SET):
        self._check()
        if type(offset) is not int or type(whence) is not int or whence not in (io.SEEK_SET, io.SEEK_CUR, io.SEEK_END):
            raise ValueError("Explicit integer offset/whence required")
        base = (0, self._position, self._identity["size_bytes"])[whence]
        position = base + offset
        if not 0 <= position <= 2**63 - 1:
            raise ValueError("Source seek outside supported byte range")
        self._position = position
        return position

    def _pread(self, length, offset):
        data = bytearray()
        while len(data) < length:
            self._check()
            block = os.pread(self._fd, length - len(data), offset + len(data))
            if not block:
                self.assert_unchanged()
                raise SourceCursorError("SOURCE_UNEXPECTED_EOF", "Short source byte read.")
            data.extend(block)
            self._physical_bytes += len(block)
        return bytes(data)

    def _block(self, index):
        if index in self._cache:
            self._hits += 1
            self._cache.move_to_end(index)
            return self._cache[index]
        self._misses += 1
        offset = index * self.block_bytes
        length = min(self.block_bytes, self._identity["size_bytes"] - offset)
        while self._cache_bytes + length > self.cache_budget_bytes:
            _, evicted = self._cache.popitem(last=False)
            self._cache_bytes -= len(evicted)
        value = self._pread(length, offset)
        self._cache[index] = value
        self._cache_bytes += len(value)
        return value

    def read(self, size=-1):
        self._check()
        if type(size) is not int or size < 0 or size > self.max_read_bytes:
            raise SourceCursorError("SOURCE_READ_BYTE_LIMIT", "Explicit bounded read size required; read-all is disabled.")
        self.assert_unchanged()
        length = min(size, max(0, self._identity["size_bytes"] - self._position))
        if not length:
            return b""
        if self.cache_budget_bytes == 0:
            value = self._pread(length, self._position)
        else:
            value = bytearray()
            offset = self._position
            while len(value) < length:
                self._check()
                index, within = divmod(offset, self.block_bytes)
                block = self._block(index)
                take = min(length - len(value), len(block) - within)
                value.extend(block[within:within + take])
                offset += take
            value = bytes(value)
        self.assert_unchanged()
        self._check()
        self._position += length
        self._logical_bytes += length
        return value

    def readinto(self, buffer):
        self._check()
        view = memoryview(buffer).cast("B")
        if view.readonly:
            raise TypeError("readinto requires writable bytes buffer")
        value = self.read(len(view))
        view[:len(value)] = value
        return len(value)

    def readall(self):
        self._check()
        raise SourceCursorError("SOURCE_READ_BYTE_LIMIT", "Implicit full-file allocation is disabled.")

    def write(self, buffer):
        self._check()
        raise io.UnsupportedOperation("Source cursor is read-only.")

    def truncate(self, size=None):
        self._check()
        raise io.UnsupportedOperation("Source cursor is read-only.")

    def statistics(self):
        return {"physical_bytes_read": self._physical_bytes, "logical_bytes_returned": self._logical_bytes,
                "cache_bytes": self._cache_bytes, "cache_entries": len(self._cache),
                "cache_hits": self._hits, "cache_misses": self._misses,
                "max_read_bytes": self.max_read_bytes, "block_bytes": self.block_bytes,
                "cache_budget_bytes": self.cache_budget_bytes,
                "native_decode_memory": "NOT_QUALIFIED"}

    def close(self):
        self._cache.clear()
        self._cache_bytes = 0
        try:
            if self._fd is not None:
                os.close(self._fd)
                self._fd = None
        finally:
            if self._parent is not None:
                self._parent.__exit__(None, None, None)
                self._parent = None
            super().close()


def buffered_source(stream, *, buffer_bytes):
    """Explicit standard-library buffered wrapper; native binding unqualified.

    No native read/qualification is implied. Buffer + cursor budgets remain
    separate from native index/decompression/output allocations.
    """
    require(isinstance(stream, BoundedSourceIO) and not stream.closed
            and type(buffer_bytes) is int and 1 <= buffer_bytes <= stream.max_read_bytes,
            "Нужен bounded source cursor и explicit buffer <= max_read_bytes.")
    return io.BufferedReader(stream, buffer_size=buffer_bytes)
