"""Verified readonly native file handle. Native reader bypasses Python byte cache.

This adapter is deliberately distinct from BoundedSourceIO. A genuine readonly
file descriptor is exposed for the pinned native binding; per-read byte/cache
limits do NOT apply. Native index/output/decompression need a separately admitted
bounded process and real CZI minimum-unit qualification before application use.
"""
from contextlib import contextmanager
import os
import stat

from .contracts import require, closed, integer
from .source_scan import IDENTITY_KEYS, FILE_FLAGS, _identity, _root_identity, _source_parent, eligible_filename
from .bounded_source_io import SourceCursorError


@contextmanager
def verified_native_source(root, record, *, expected_root, max_file_bytes, buffer_bytes):
    closed(record, {"relative_path", "kind", "eligibility", "reason", "identity"})
    require(record["kind"] == "FILE" and record["eligibility"] == "ELIGIBLE"
            and isinstance(record["relative_path"], str)
            and eligible_filename(record["relative_path"].rsplit("/", 1)[-1]), "Нужен eligible source record.")
    closed(record["identity"], IDENTITY_KEYS)
    require(all(integer(record["identity"][k]) for k in ("device", "inode", "size_bytes"))
            and all(type(record["identity"][k]) is int for k in ("mtime_ns", "ctime_ns")),
            "Некорректная source identity.")
    require(type(max_file_bytes) is int and 0 <= max_file_bytes <= 2**63 - 1
            and type(buffer_bytes) is int and 1 <= buffer_bytes <= 8 * 1024 * 1024,
            "Нужны explicit source/buffer byte limits.")
    identity = dict(record["identity"])
    if identity["size_bytes"] > max_file_bytes:
        raise SourceCursorError("SOURCE_FILE_BYTE_LIMIT", "Source exceeds explicit file budget.")
    relative = record["relative_path"]
    with _source_parent(root, relative, expected_root) as (parent, name):
        fd = os.open(name, FILE_FLAGS, dir_fd=parent)
        handle = None
        try:
            info = os.fstat(fd)
            if not stat.S_ISREG(info.st_mode) or _identity(info) != identity:
                raise SourceCursorError("SOURCE_CHANGED", "Source identity changed before native handle.")
            handle = os.fdopen(fd, "rb", buffering=buffer_bytes)
            fd = None
            try:
                yield handle
            finally:
                # A worker must keep the verified handle alive until this scope ends.
                if handle.closed:
                    raise SourceCursorError("SOURCE_HANDLE_CLOSED_EARLY", "Native source handle closed before lineage verification.")
                with _source_parent(root, relative, expected_root) as (current_parent, current_name):
                    path_info = os.stat(current_name, dir_fd=current_parent, follow_symlinks=False)
                    if (_root_identity(os.fstat(parent)) != _root_identity(os.fstat(current_parent))
                            or not stat.S_ISREG(path_info.st_mode)
                            or _identity(os.fstat(handle.fileno())) != identity or _identity(path_info) != identity):
                        raise SourceCursorError("SOURCE_CHANGED", "Native source changed during read.")
        finally:
            if handle is not None:
                handle.close()
            elif fd is not None:
                os.close(fd)
